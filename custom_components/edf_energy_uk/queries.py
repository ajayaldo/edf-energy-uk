"""Read-only GraphQL queries, validated against EDF's published schema.

Names, postal addresses, emails, phone numbers and bank details are
deliberately never requested.
"""

_MONEY = "{ amountAsMinorUnits }"

LOGIN = """
mutation Login($input: ObtainJSONWebTokenInput!) {
  obtainKrakenToken(input: $input) { token refreshToken refreshExpiresIn }
}"""

DISCOVER = """
query Discover($account: String!) {
  account(accountNumber: $account) {
    number
    properties {
      id
      electricityMeterPoints {
        mpan
        direction
        meters(includeInactive: false) {
          serialNumber
          smartImportElectricityMeter { deviceId }
        }
      }
      gasMeterPoints {
        mprn
        meters(includeInactive: false) {
          serialNumber
          smartGasMeter { deviceId }
        }
      }
    }
  }
}"""

ACCOUNT = f"""
query Account($account: String!) {{
  account(accountNumber: $account) {{
    status
    accountType
    createdAt
    balanceDetails {_MONEY}
    overdueBalanceDetails {_MONEY}
    projectedBalanceDetails {_MONEY}
    recommendedBalanceAdjustment
    shouldReviewPayments
    canRenewTariff
    canChangePayments
    canRequestRefund
    requestRefundEligibility {{ canRequestRefund reason }}
    maximumRefund {{ amountDetails {_MONEY} recommendedBalance reasonToRecommendAmount }}
    commsDeliveryPreference
    ledgers {{ name ledgerType balanceDetails {_MONEY} affectsAccountBalance }}
  }}
}}"""

BILLING = """
query Billing($account: String!) {
  account(accountNumber: $account) {
    billingOptions {
      periodStartDay
      periodLength
      periodLengthMultiplier
      isFixed
      currentBillingPeriodStartDate
      currentBillingPeriodEndDate
      nextBillingDate
    }
    bills(first: 12, orderBy: ISSUED_DATE_DESC) {
      edges { node {
        id billType fromDate toDate issuedDate
        ... on StatementType {
          openingBalance closingBalance paymentDueDate
          consumptionStartDate consumptionEndDate isFinal status
          totalCharges { netTotal taxTotal grossTotal }
          totalCredits { netTotal taxTotal grossTotal }
        }
      } }
    }
  }
}"""

PAYMENTS = f"""
query Payments($account: String!, $forecastTo: Date!) {{
  account(accountNumber: $account) {{
    paymentSchedules(active: true, first: 3) {{
      edges {{ node {{
        validFrom validTo reason paymentDay paymentFrequency paymentFrequencyMultiplier
        paymentAmount isVariablePaymentAmount isPaymentHoliday scheduleType
        paymentAdequacyAdjustment
      }} }}
    }}
    paginatedPaymentForecast(dateTo: $forecastTo, first: 6) {{
      edges {{ node {{ date amount method }} }}
    }}
    directDebitInstructions(first: 1) {{ edges {{ node {{ status }} }} }}
    transactions(first: 20, orderBy: POSTED_DATE_DESC) {{
      edges {{ node {{
        __typename postedDate title isReversed
        amountDetails {_MONEY}
        balanceCarriedForwardDetails {_MONEY}
      }} }}
    }}
  }}
}}"""

PAYMENT_REVIEW = f"""
query PaymentReview($account: String!) {{
  account(accountNumber: $account) {{
    paymentAdequacy {{
      suggestedDirectDebitAmountDetails {_MONEY}
      minimumDirectDebitAmountDetails {_MONEY}
      balanceAdjustmentDetails {_MONEY}
      currentBalance targetBalance reviewedAt
    }}
  }}
}}"""

LIVE_PAYMENT_REVIEW = f"""
query LivePaymentReview($account: String!) {{
  livePaymentAdequacy(accountNumber: $account) {{
    recommendedPayment {{ totalDetails {_MONEY} ongoing adjustment }}
    currentBalance targetBalance reviewedOn
    estimatedConsumption {{ sourceName usage }}
  }}
}}"""

_TARIFF = "id displayName fullName description productCode tariffCode standingCharge preVatStandingCharge isExport tags"
_ELEC_TARIFF = f"""
        tariff {{
          __typename
          ... on StandardTariff {{ {_TARIFF} unitRate preVatUnitRate }}
          ... on DayNightTariff {{ {_TARIFF} dayRate nightRate }}
          ... on ThreeRateTariff {{ {_TARIFF} dayRate nightRate offPeakRate }}
          ... on FourRateEvTariff {{ {_TARIFF} }}
          ... on HalfHourlyTariff {{ {_TARIFF} unitRates {{ validFrom validTo value preVatValue rateType }} }}
          ... on PrepayTariff {{ {_TARIFF} unitRate }}
        }}"""
_AGREEMENT = "id validFrom validTo agreedFrom isRevoked rescissionDeadlineAt ratesAgreedAt"

ELECTRICITY_SUPPLY = f"""
query ElectricitySupply($account: String!) {{
  account(accountNumber: $account) {{
    electricityAgreements(active: true) {{
      {_AGREEMENT}
      timeOfUseScheme {{ name timezone timeslots {{ timeslot activeFrom activeTo weekdays weekends }} }}
      {_ELEC_TARIFF}
      meterPoint {{
        mpan status direction energisationStatus profileClass gspGroupId measurementClass
        smartStartDate dccServiceFlag ihdStatus lastValidatedReadingDate
        isDueTariffRenewal canRenewTariff isMhhsEnabled marketSegment isOnSupply
        isMeterReadingDue
        latestSupplyPeriod {{ supplyStartAt supplyEndAt }}
        meters(includeInactive: false) {{
          serialNumber makeAndType meterType installationDate lastInspectionDate
          certifiedUntil location retrievalMethod consumptionUnits isDigital
          hasAndAllowsHhReadings isRts
          registers {{ identifier name digits unitRateType timePatternRegime eac }}
          smartImportElectricityMeter {{ deviceId status type manufacturer model firmwareVersion paymentMode }}
        }}
      }}
    }}
  }}
}}"""

GAS_SUPPLY = f"""
query GasSupply($account: String!) {{
  account(accountNumber: $account) {{
    gasAgreements(active: true) {{
      {_AGREEMENT}
      tariff {{ {_TARIFF} unitRate preVatUnitRate }}
      meterPoint {{
        mprn status ldz supplyClass formulaYearSmpAq smartStartDate
        isDueTariffRenewal canRenewTariff isOnSupply isMeterReadingDue
        latestSupplyPeriod {{ supplyStartAt supplyEndAt }}
        meters(includeInactive: false) {{
          serialNumber modelName manufacturerCode manufacturedYear mechanism units imperial
          installationDate lastInspectionDate location correction consumptionUnits
          status hasAndAllowsHhReadings
          registers {{ identifier name digits }}
          smartGasMeter {{ deviceId status type manufacturer model firmwareVersion paymentMode }}
        }}
      }}
    }}
  }}
}}"""

_READING = """edges { node {
              readAt readingSource readingType source
              registers { identifier name value isQuarantined }
            } }"""


def readings(fuel: str) -> str:
    """Meter readings. Both ends are fetched because the sort order is undocumented."""
    point_id = "mpan" if fuel == "electricity" else "mprn"
    return f"""
query {fuel.title()}Readings($account: String!) {{
  account(accountNumber: $account) {{
    {fuel}Agreements(active: true) {{
      meterPoint {{
        {point_id}
        meters(includeInactive: false) {{
          serialNumber
          head: readings(first: 5) {{ {_READING} }}
          tail: readings(last: 5) {{ {_READING} }}
        }}
      }}
    }}
  }}
}}"""


def meter_consumption(fuel: str) -> str:
    """Daily usage recorded against the meter: a second route to usage data."""
    point_id = "mpan" if fuel == "electricity" else "mprn"
    return f"""
query {fuel.title()}Consumption($account: String!, $start: DateTime!, $tz: String!) {{
  account(accountNumber: $account) {{
    {fuel}Agreements(active: true) {{
      meterPoint {{
        {point_id}
        meters(includeInactive: false) {{
          serialNumber
          consumptionUnits
          consumption(startAt: $start, grouping: DAY, timezone: $tz, first: 40) {{
            edges {{ node {{ startAt endAt value }} }}
          }}
        }}
      }}
    }}
  }}
}}"""


def charges(fuel: str) -> str:
    """EDF's own daily charges for each agreement (before VAT)."""
    point_id = "mpan" if fuel == "electricity" else "mprn"
    item = f"edges {{ node {{ startAt endAt numberOfUnits settlementUnit netAmountDetails {_MONEY} }} }}"
    return f"""
query {fuel.title()}Charges($account: String!, $start: DateTime!, $tz: String!) {{
  account(accountNumber: $account) {{
    {fuel}Agreements(active: true) {{
      meterPoint {{ {point_id} }}
      usage: lineItems(startAt: $start, grouping: DAY, itemType: CONSUMPTION_CHARGE, timezone: $tz, first: 40) {{ {item} }}
      standing: lineItems(startAt: $start, grouping: DAY, itemType: STANDING_CHARGE, timezone: $tz, first: 40) {{ {item} }}
    }}
  }}
}}"""


MEASUREMENTS = """
query Measurements($property: ID!, $start: DateTime!, $end: DateTime!, $tz: String!, $filters: [UtilityFiltersInput]) {
  property(id: $property) {
    measurements(startAt: $start, endAt: $end, timezone: $tz, utilityFilters: $filters, first: 100) {
      edges { node {
        value unit readAt
        ... on IntervalMeasurementType { startAt endAt }
        metaData { statistics {
          type label value
          costInclTax { estimatedAmount costCurrency }
        } }
      } }
    }
  }
}"""

TELEMETRY = """
query Telemetry($device: String!) {
  smartMeterTelemetry(deviceId: $device) { readAt consumption export demand }
}"""

SMART_METER = """
query SmartMeter($account: String!, $property: ID!) {
  smartMeterDataPreferences(accountNumber: $account) {
    readingFrequency readingsAnalysisConsentProvided readingsAnalysisConsentUpdatedDatetime
  }
  property(id: $property) { wanCoverage }
}"""

EXTRAS = """
query Extras($account: String!) {
  account(accountNumber: $account) {
    greenAccomplishments { savedTrees savedCo2InKgs }
    rewards { paymentDate schemeType rewardAmount paymentStatus }
    referralsCreated
    campaigns { name startDate expiryDate }
  }
  activeCampaignOffers(accountNumber: $account) { name expiryDate }
}"""

DEVICES = """
query Devices($account: String!) {
  devices(accountNumber: $account) {
    id name deviceType
    status { current currentState isSuspended }
  }
}"""

RATE_LIMIT = """
query RateLimit {
  rateLimitInfo { pointsAllowanceRateLimit { limit remainingPoints usedPoints isBlocked } }
}"""

ALL = {
    "LOGIN": LOGIN, "DISCOVER": DISCOVER, "ACCOUNT": ACCOUNT, "BILLING": BILLING,
    "PAYMENTS": PAYMENTS, "PAYMENT_REVIEW": PAYMENT_REVIEW,
    "LIVE_PAYMENT_REVIEW": LIVE_PAYMENT_REVIEW,
    "ELECTRICITY_SUPPLY": ELECTRICITY_SUPPLY, "GAS_SUPPLY": GAS_SUPPLY,
    "ELECTRICITY_READINGS": readings("electricity"), "GAS_READINGS": readings("gas"),
    "ELECTRICITY_CONSUMPTION": meter_consumption("electricity"),
    "GAS_CONSUMPTION": meter_consumption("gas"),
    "ELECTRICITY_CHARGES": charges("electricity"), "GAS_CHARGES": charges("gas"),
    "MEASUREMENTS": MEASUREMENTS, "TELEMETRY": TELEMETRY, "SMART_METER": SMART_METER,
    "EXTRAS": EXTRAS, "DEVICES": DEVICES, "RATE_LIMIT": RATE_LIMIT,
}
