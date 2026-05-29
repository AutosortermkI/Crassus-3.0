# Crassus 3.0

Crassus 3.0 is a Tastytrade-only trading webhook system. It receives
TradingView alerts, validates operator safety gates, and routes stock or
explicit-contract option orders to Tastytrade OTOCO order endpoints.

The migration deliberately removes broker fallback paths and external market
data fetching from the runtime. Option alerts must carry the contract identity
needed for order entry.

## Runtime Flow

1. TradingView sends `POST /api/trade` with the shared webhook token.
2. `function_app/parser.py` normalizes the alert into a parsed signal.
3. Safety gates check operator halt, Tastytrade test/live mode, daily-loss
   configuration, duplicate signal fingerprints, position limits, and buying
   power.
4. Stock alerts build a Tastytrade equity OTOCO order.
5. Option alerts build a Tastytrade equity-option OTOCO order from an explicit
   contract symbol, or from expiration/type/strike fields that can be converted
   into an OCC-style contract symbol.
6. The dashboard surfaces credentials, portfolio, positions, recent orders,
   webhook forwarding, and configuration sync.

## Required Credentials

Credentials can be entered through the dashboard or set in `.env`.

Required for broker execution:

```env
ORDER_BROKER=tastytrade
TASTYTRADE_ACCOUNT_NUMBER=
TASTYTRADE_CLIENT_SECRET=
TASTYTRADE_REFRESH_TOKEN=
WEBHOOK_AUTH_TOKEN=
```

Default safety posture:

```env
TASTYTRADE_IS_TEST=true
TASTYTRADE_DRY_RUN=true
```

Production trading requires both:

```env
TASTYTRADE_IS_TEST=false
LIVE_TRADING_CONFIRMED=yes
```

Keep `TASTYTRADE_DRY_RUN=true` until the Tastytrade dry-run response is
accepted for the exact account and strategy settings you intend to use.

## Alert Requirements

Stock alerts require ticker, side, strategy, mode, and price.

Option alerts require the same fields plus one of:

```text
option_symbol
```

or all of:

```text
expiration
option_type
strike
```

The webhook handler does not select contracts. Contract selection belongs in
the upstream strategy or alert-generation process so the order path only routes
verified intent.

## Local Setup

```bash
./setup.sh
./run_dashboard.sh
```

Function-only local run:

```bash
./run_crassus.sh
```

Tests:

```bash
./run_tests.sh
```

## Backtesting

Backtests run from real local CSV inputs. The runner does not download market
data or create synthetic signals.

```bash
python run_backtest.py --bars-csv path/to/bars.csv --signals-csv path/to/signals.csv
```

Bars CSV columns:

```text
timestamp,open,high,low,close,volume
```

Signals CSV columns:

```text
timestamp,ticker,side,price,strategy,mode
```

## Main Modules

```text
function_app/function_app.py       Azure Function entry point
function_app/tastytrade_orders.py  Tastytrade OAuth, payloads, account checks
function_app/parser.py             TradingView payload parsing
function_app/safety.py             operator, live-mode, and loss-limit gates
dashboard/app.py                   Flask dashboard and API routes
dashboard/tastytrade_client.py     Dashboard broker status client
backtesting/                       CSV-driven backtesting engine
```

## Deployment

Use the deployment scripts after `.env` has the Azure naming values and webhook
token you want persisted:

```bash
./deploy_azure.sh
```

The hosted dashboard can sync Tastytrade credentials into Azure app settings or
Key Vault references, depending on `AZURE_USE_KEY_VAULT`.
