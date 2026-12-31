<p align="center">
  <img src="custom_components/edf_energy_plus/brand/icon@2x.png" alt="EDF logo" width="140">
</p>

# EDF Energy UK (Kraken)

A read-only Home Assistant integration for EDF Energy customers in the UK. It shows your electricity and gas
prices, usage, costs, meter readings, tariffs, balance and bills, using EDF's customer API.

> [!IMPORTANT]
> **This is a completely unofficial project.** It has no affiliation with EDF, EDF Energy, Kraken, Kraken
> Technologies or Octopus Energy, and none of them made, endorse, sponsor or support it. It is intended for
> personal use only, with your own EDF account. It comes with no warranty, so check anything that matters
> against your EDF bill or the EDF app.
>
> EDF and Kraken are trademarks of their owners. The names and the EDF logo are used only to identify the
> service this integration connects to.

## What you get

Three devices, each with its own sensors. A sensor appears only once EDF has a value for it.

| Device | Examples |
| --- | --- |
| **EDF Account** | Balance, last bill, Direct Debit status, offers, account status |
| **EDF Electricity MPAN** | Current rate, next rate change, standing charge, usage and cost, tariff, contract end, meter reading |
| **EDF Gas MPRN** | Current rate, standing charge, usage and cost, tariff, contract end, meter reading |

The "Data feeds working" sensor lists each type of data and any error code EDF returned, so one refused
request does not blank the rest.

## Requirements

- Home Assistant 2026.12 or later
- An EDF Energy account in the UK, with your email, password and account number (it starts with `A-`)

## Install

1. Open the Marketplace (HACS) in Home Assistant.
2. If EDF Energy UK (Kraken) is not listed, add `https://github.com/ajayaldo/ha-edf-energy-plus` as a custom repository
   with the type **Integration**.
3. Download **EDF Energy UK (Kraken)** and restart Home Assistant.
4. Go to **Settings > Devices & services > Add integration** and choose **EDF Energy UK (Kraken)**.

To install by hand, copy `custom_components/edf_energy_plus` into Home Assistant's `custom_components` folder and restart.

To remove it, delete the integration in **Devices & services**, remove the download, then restart.

## Privacy and sign-in

- The integration talks only to EDF's API at `api.edfgb-kraken.energy`. It sends nothing to the author.
- Your email, password and a refresh token are stored in Home Assistant's own configuration on your system.
- If you already use the separate `edf_energy` integration, setup can copy its login, but only if you choose that.
- It never requests names, addresses, phone numbers or bank details, and it never changes your EDF account.
- Your account, MPAN and MPRN numbers are shown in the device details and "Number" sensors, so hide them in screenshots.
- The diagnostics download has account, meter and device numbers masked.

## Known limits

- EDF has marked email and password sign-in as deprecated, with removal due on or after 21 September 2026. It still
  worked on 31 December 2026, but sign-in may stop working if EDF removes it.
- Live electricity readings depend on EDF allowing them for your account.
- Usage arrives after EDF has processed it, often a day or two later.
- It has been tested with simulated EDF data and one real account.

## Help

Report problems in [Issues](https://github.com/ajayaldo/ha-edf-energy-plus/issues) and attach the diagnostics download.
Never post your password, account number or meter numbers. Please do not contact EDF or Kraken about this integration.

## Development

Run `schema/fetch.py` first: it downloads EDF's schema, which is not kept in this repository.
`tests/check_queries.py` checks the queries against it, `tests/run.py` runs the unit tests (needs
`pytest-homeassistant-custom-component` and `graphql-core`), and `tests/smoke_live.py` starts a real
Home Assistant on localhost against a fake EDF. None of them use a real EDF account.

## Licence

The code is under the [MIT licence](LICENSE). The licence does not cover EDF's name or logo.
