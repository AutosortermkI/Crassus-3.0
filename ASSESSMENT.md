# Crassus 3.0 Migration Assessment

This assessment tracks the current migration target: a Tastytrade-only runtime
with no broker fallback path and no runtime market-data fetching.

## Completed Migration Scope

- New `Crassus3.0` repo initialized from the clean tracked prior source.
- Tastytrade is the only accepted `ORDER_BROKER` value.
- Stock execution routes through Tastytrade equity OTOCO orders.
- Option execution routes through Tastytrade equity-option OTOCO orders.
- Option alerts require explicit contract identity from the alert payload.
- Dashboard credential, portfolio, position, and order APIs use Tastytrade.
- Backtesting now requires real local bars and signals CSV inputs.
- Setup and deployment templates are aligned with Tastytrade credentials.

## Safety Posture

- Test/cert mode is the default with `TASTYTRADE_IS_TEST=true`.
- Dry-run order validation is the default with `TASTYTRADE_DRY_RUN=true`.
- Production mode is blocked unless `LIVE_TRADING_CONFIRMED=yes`.
- Operator halt, duplicate-signal rejection, position-limit checks, buying-power
  checks, and daily-loss gates remain active.

## Credential Handoff

The next manual step is entering real Tastytrade credentials:

- `TASTYTRADE_ACCOUNT_NUMBER`
- `TASTYTRADE_CLIENT_SECRET`
- `TASTYTRADE_REFRESH_TOKEN`

Use the dashboard credential form or set them in `.env`. Keep dry-run enabled
until the exact stock and option order shapes pass Tastytrade preflight for the
account.

## Release Gate

Before live use, run the full test suite, confirm no stale broker or market-data
fetch paths remain, and perform Tastytrade dry-run validation with the real
account credentials.
