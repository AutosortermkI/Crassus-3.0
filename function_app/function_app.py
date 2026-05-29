"""
Crassus 3.0 -- Azure Function entry point.

HTTP trigger that receives TradingView webhook alerts and routes them
to Tastytrade stock or explicit-contract options bracket-order logic.

Flow:
  1. Authenticate via ``X-Webhook-Token`` header or ``?token=`` query param
  2. Parse the TradingView ``content`` string
  3. Look up strategy configuration
  4. Route to Tastytrade stock or explicit-contract option order path
  5. Return structured JSON HTTP response

Endpoint: ``POST /api/trade``
"""

import hmac
import os
import json
import logging
from datetime import datetime, timezone
from typing import Optional

import azure.functions as func

from parser import parse_webhook_payload, ParseError
from strategy import (
    get_strategy,
    compute_stock_bracket_prices,
    compute_options_exit_prices,
    UnknownStrategyError,
)
from risk import (
    compute_options_qty,
    compute_stock_qty,
    get_max_dollar_risk,
    InsufficientBuyingPowerError,
    MaxPositionsExceededError,
)
from dedup import is_duplicate_signal
from safety import (
    check_operator_halt,
    check_live_trading_gate,
    LiveTradingNotConfirmedError,
    TradingHaltedError,
    DailyLossLimitExceededError,
)
from tastytrade_orders import (
    TastytradeAPIError,
    TastytradeBracketParams,
    TastytradeConfigurationError,
    TastytradeOptionParams,
    get_order_broker,
    get_tastytrade_account_equity,
    get_tastytrade_client,
    resolve_tastytrade_option_symbol,
    submit_tastytrade_option_order,
    submit_tastytrade_stock_order,
    tastytrade_dry_run_enabled,
    validate_tastytrade_buying_power,
    validate_tastytrade_position_limit,
)
from utils import (
    generate_correlation_id,
    log_structured,
    get_logger,
    round_stock_price,
    round_options_price,
)
from webhook_activity import (
    build_signature,
    get_webhook_activity_snapshot,
    record_webhook_event,
)

logger = get_logger(__name__)

# ------------------------------------------------------------------
# App settings (Environment Variables)
# ------------------------------------------------------------------
WEBHOOK_AUTH_TOKEN = os.environ.get("WEBHOOK_AUTH_TOKEN", "")

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)


# ======================================================================
# HTTP Trigger
# ======================================================================

@app.route(route="trade", methods=["POST"])
def trade(req: func.HttpRequest) -> func.HttpResponse:
    """Main webhook handler: authenticate -> parse -> route -> order."""

    correlation_id = generate_correlation_id()
    log_structured(logger, logging.INFO, "Received trade request", correlation_id)

    # ----------------------------------------------------------------
    # 1. Authentication: validate token (header or query parameter)
    # ----------------------------------------------------------------
    token = req.headers.get("X-Webhook-Token", "") or req.params.get("token", "")
    if not token or not hmac.compare_digest(token, WEBHOOK_AUTH_TOKEN):
        log_structured(logger, logging.WARNING, "Unauthorized request", correlation_id)
        return _json_response({"error": "Unauthorized", "correlation_id": correlation_id}, 401)

    # ----------------------------------------------------------------
    # 2. Parse webhook body
    # ----------------------------------------------------------------
    try:
        data = req.get_json()
    except ValueError:
        log_structured(logger, logging.WARNING, "Invalid JSON body", correlation_id)
        return _json_response({"error": "Invalid JSON", "correlation_id": correlation_id}, 400)

    signal = None

    try:
        signal = parse_webhook_payload(data)
    except ParseError as e:
        log_structured(logger, logging.WARNING, f"Parse error: {e}", correlation_id)
        response = _json_response({"error": str(e), "correlation_id": correlation_id}, 400)
        _record_activity(data, correlation_id, response, signal=None, parse_error=str(e))
        return response

    # ----------------------------------------------------------------
    # 2a. Trading safety gates
    # ----------------------------------------------------------------
    try:
        _check_request_safety(correlation_id)
    except LiveTradingNotConfirmedError as e:
        response = _json_response({"error": str(e), "correlation_id": correlation_id}, 403)
        _record_activity(data, correlation_id, response, signal=signal, parse_error=str(e))
        return response
    except TradingHaltedError as e:
        response = _json_response({"error": str(e), "correlation_id": correlation_id}, 503)
        _record_activity(data, correlation_id, response, signal=signal, parse_error=str(e))
        return response
    except DailyLossLimitExceededError as e:
        response = _json_response({"error": str(e), "correlation_id": correlation_id}, 403)
        _record_activity(data, correlation_id, response, signal=signal, parse_error=str(e))
        return response
    except TastytradeConfigurationError as e:
        response = _json_response(
            {"error": str(e), "broker": "tastytrade", "correlation_id": correlation_id},
            503,
        )
        _record_activity(data, correlation_id, response, signal=signal, parse_error=str(e))
        return response
    except TastytradeAPIError as e:
        response = _json_response(
            {
                "error": f"Tastytrade API error: {str(e)}",
                "broker": "tastytrade",
                "correlation_id": correlation_id,
            },
            502,
        )
        _record_activity(data, correlation_id, response, signal=signal, parse_error=str(e))
        return response

    log_structured(
        logger, logging.INFO, "Signal parsed", correlation_id,
        ticker=signal.ticker, side=signal.side,
        strategy=signal.strategy, price=signal.price, mode=signal.mode,
    )

    # ----------------------------------------------------------------
    # 2b. Signal deduplication
    # ----------------------------------------------------------------
    if is_duplicate_signal(
        ticker=signal.ticker,
        side=signal.side,
        strategy=signal.strategy,
        mode=signal.mode,
        price=signal.price,
        correlation_id=correlation_id,
    ):
        log_structured(
            logger, logging.WARNING, "Duplicate signal rejected", correlation_id,
            ticker=signal.ticker, side=signal.side, strategy=signal.strategy,
        )
        return _json_response({
            "error": "Duplicate signal",
            "detail": "This signal was already processed recently",
            "correlation_id": correlation_id,
        }, 409)

    # ----------------------------------------------------------------
    # 3. Strategy lookup
    # ----------------------------------------------------------------
    try:
        strategy_config = get_strategy(signal.strategy)
    except UnknownStrategyError as e:
        log_structured(logger, logging.WARNING, f"Unknown strategy: {e}", correlation_id)
        response = _json_response({"error": str(e), "correlation_id": correlation_id}, 400)
        _record_activity(data, correlation_id, response, signal=signal, parse_error=str(e))
        return response

    # ----------------------------------------------------------------
    # 4. Route: stock or options
    # ----------------------------------------------------------------
    try:
        if signal.mode == "stock":
            response = _handle_stock_order(signal, strategy_config, correlation_id)
        elif signal.mode == "options":
            response = _handle_options_order(signal, strategy_config, correlation_id)
        else:
            response = _json_response(
                {"error": f"Unsupported mode: {signal.mode}", "correlation_id": correlation_id},
                400,
            )
        _record_activity(data, correlation_id, response, signal=signal)
        return response

    except TastytradeConfigurationError as e:
        log_structured(
            logger, logging.ERROR, f"Tastytrade configuration error: {e}", correlation_id,
            symbol=signal.ticker, mode=signal.mode,
        )
        response = _json_response(
            {"error": str(e), "broker": "tastytrade", "correlation_id": correlation_id},
            503,
        )
        _record_activity(data, correlation_id, response, signal=signal, parse_error=str(e))
        return response

    except TastytradeAPIError as e:
        log_structured(
            logger, logging.ERROR, f"Tastytrade API error: {e}", correlation_id,
            symbol=signal.ticker, mode=signal.mode, status_code=e.status_code,
        )
        response = _json_response(
            {"error": f"Tastytrade API error: {str(e)}", "broker": "tastytrade", "correlation_id": correlation_id},
            502,
        )
        _record_activity(data, correlation_id, response, signal=signal, parse_error=str(e))
        return response

    except Exception as e:
        log_structured(
            logger, logging.ERROR, f"Internal error: {e}", correlation_id,
            symbol=signal.ticker, mode=signal.mode,
        )
        response = _json_response(
            {"error": f"Internal error: {str(e)}", "correlation_id": correlation_id},
            500,
        )
        _record_activity(data, correlation_id, response, signal=signal, parse_error=str(e))
        return response


@app.route(route="webhook-activity", methods=["GET"])
def webhook_activity(req: func.HttpRequest) -> func.HttpResponse:
    """Return recent webhook snapshots and the active-webhook rollup."""
    correlation_id = generate_correlation_id()
    token = req.headers.get("X-Webhook-Token", "") or req.params.get("token", "")
    if not token or not hmac.compare_digest(token, WEBHOOK_AUTH_TOKEN):
        return _json_response({"error": "Unauthorized", "correlation_id": correlation_id}, 401)

    try:
        active_minutes = int(req.params.get("active_minutes", "60"))
    except ValueError:
        active_minutes = 60
    try:
        recent_limit = int(req.params.get("limit", "20"))
    except ValueError:
        recent_limit = 20

    snapshot = get_webhook_activity_snapshot(
        active_minutes=max(1, active_minutes),
        recent_limit=max(1, recent_limit),
    )
    snapshot["correlation_id"] = correlation_id
    return _json_response(snapshot, 200)


# ======================================================================
# Internal route handlers
# ======================================================================

def _handle_stock_order(signal, strategy_config, correlation_id: str) -> func.HttpResponse:
    """Process a stock bracket order with Tastytrade safety checks."""
    get_order_broker()
    return _handle_tastytrade_stock_order(signal, strategy_config, correlation_id)


def _handle_tastytrade_stock_order(signal, strategy_config, correlation_id: str) -> func.HttpResponse:
    """Process a Tastytrade stock OTOCO order with broker-specific checks."""
    client = get_tastytrade_client()

    try:
        validate_tastytrade_position_limit(client, correlation_id)
    except MaxPositionsExceededError as e:
        log_structured(logger, logging.WARNING, str(e), correlation_id)
        return _json_response({"error": str(e), "broker": "tastytrade", "correlation_id": correlation_id}, 429)

    tp, stop, stop_limit = compute_stock_bracket_prices(
        entry_price=signal.price,
        side=signal.side,
        config=strategy_config,
    )

    try:
        equity = get_tastytrade_account_equity(client)
    except Exception as e:
        log_structured(logger, logging.ERROR, f"Failed to fetch Tastytrade equity: {e}", correlation_id)
        equity = None

    qty = compute_stock_qty(
        entry_price=signal.price,
        stop_loss_pct=strategy_config.stock_sl_pct,
        account_equity=equity,
    )

    required_dollars = qty * signal.price
    try:
        validate_tastytrade_buying_power(client, required_dollars, correlation_id)
    except InsufficientBuyingPowerError as e:
        return _json_response({"error": str(e), "broker": "tastytrade", "correlation_id": correlation_id}, 422)

    params = TastytradeBracketParams(
        symbol=signal.ticker,
        side=signal.side,
        qty=qty,
        entry_price=signal.price,
        take_profit_price=tp,
        stop_price=stop,
        stop_limit_price=stop_limit,
    )
    order_id = submit_tastytrade_stock_order(client, params, correlation_id)

    log_structured(
        logger, logging.INFO, "Tastytrade stock order completed", correlation_id,
        order_id=order_id, symbol=signal.ticker,
        side=signal.side, strategy=signal.strategy,
        dry_run=tastytrade_dry_run_enabled(),
    )

    return _json_response({
        "status": "ok",
        "broker": "tastytrade",
        "dry_run": tastytrade_dry_run_enabled(),
        "mode": "stock",
        "order_id": order_id,
        "symbol": signal.ticker,
        "side": signal.side,
        "qty": qty,
        "entry_price": round_stock_price(signal.price),
        "take_profit": round_stock_price(tp),
        "stop_loss": round_stock_price(stop),
        "stop_limit": round_stock_price(stop_limit),
        "strategy": signal.strategy,
        "correlation_id": correlation_id,
    }, 200)


def _handle_options_order(signal, strategy_config, correlation_id: str) -> func.HttpResponse:
    """Process an explicit-contract Tastytrade options OTOCO order."""
    get_order_broker()

    try:
        contract_symbol = _resolve_signal_option_symbol(signal)
    except ValueError as e:
        return _json_response(
            {"error": str(e), "broker": "tastytrade", "mode": "options", "correlation_id": correlation_id},
            400,
        )

    client = get_tastytrade_client()

    try:
        validate_tastytrade_position_limit(client, correlation_id)
    except MaxPositionsExceededError as e:
        log_structured(logger, logging.WARNING, str(e), correlation_id)
        return _json_response({"error": str(e), "broker": "tastytrade", "correlation_id": correlation_id}, 429)

    tp_price, sl_price = compute_options_exit_prices(
        premium=signal.price,
        side=signal.side,
        config=strategy_config,
    )

    max_risk = get_max_dollar_risk()
    qty = compute_options_qty(
        max_dollar_risk=max_risk,
        stop_loss_pct=strategy_config.options_sl_pct,
        premium_price=signal.price,
    )

    required_dollars = qty * signal.price * 100.0
    try:
        validate_tastytrade_buying_power(client, required_dollars, correlation_id)
    except InsufficientBuyingPowerError as e:
        return _json_response({"error": str(e), "broker": "tastytrade", "correlation_id": correlation_id}, 422)

    params = TastytradeOptionParams(
        contract_symbol=contract_symbol,
        underlying=signal.ticker,
        side=signal.side,
        qty=qty,
        entry_price=signal.price,
        take_profit_price=tp_price,
        stop_price=sl_price,
        stop_limit_price=sl_price,
    )
    order_id = submit_tastytrade_option_order(client, params, correlation_id)

    log_structured(
        logger, logging.INFO, "Tastytrade option order completed", correlation_id,
        order_id=order_id, contract=contract_symbol,
        underlying=signal.ticker, side=signal.side, strategy=signal.strategy,
        dry_run=tastytrade_dry_run_enabled(),
    )

    return _json_response({
        "status": "ok",
        "broker": "tastytrade",
        "dry_run": tastytrade_dry_run_enabled(),
        "mode": "options",
        "order_id": order_id,
        "contract": contract_symbol,
        "underlying": signal.ticker,
        "side": signal.side,
        "qty": qty,
        "premium": round_options_price(signal.price),
        "take_profit": round_options_price(tp_price),
        "stop_loss": round_options_price(sl_price),
        "strategy": signal.strategy,
        "max_dollar_risk": max_risk,
        "correlation_id": correlation_id,
    }, 200)


# ======================================================================
# Helpers
# ======================================================================

def _record_activity(
    payload: dict,
    correlation_id: str,
    response: func.HttpResponse,
    signal=None,
    parse_error: Optional[str] = None,
) -> None:
    """Persist a webhook snapshot for the Azure-centric dashboard."""
    try:
        body = json.loads(response.get_body())
    except Exception:
        body = {"raw_body": response.get_body().decode("utf-8", errors="replace")}

    parsed = None
    if signal is not None:
        parsed = {
            "ticker": signal.ticker,
            "side": signal.side,
            "strategy": signal.strategy,
            "price": signal.price,
            "mode": signal.mode,
            "volume": signal.volume,
            "time": signal.time,
            "option_symbol": signal.option_symbol,
            "option_expiration": signal.option_expiration,
            "option_type": signal.option_type,
            "option_strike": signal.option_strike,
        }

    event = {
        "id": correlation_id,
        "received_at": datetime.now(timezone.utc).isoformat(),
        "payload": payload,
        "parsed": parsed,
        "parse_error": parse_error,
        "execution": {
            "ok": response.status_code < 400,
            "status_code": response.status_code,
            "body": body,
            "message": "executed" if response.status_code < 400 else body.get("error", "error"),
        },
        "signature": build_signature(parsed),
    }
    record_webhook_event(event)
    log_structured(logger, logging.INFO, "Webhook activity recorded", correlation_id)
    return None


def _check_request_safety(correlation_id: str) -> bool:
    get_order_broker()
    return check_tastytrade_trading_safety(correlation_id)


def _resolve_signal_option_symbol(signal) -> str:
    try:
        return resolve_tastytrade_option_symbol(
            {
                "option_symbol": signal.option_symbol,
                "contract_symbol": signal.option_symbol,
                "underlying": signal.ticker,
                "expiration": signal.option_expiration,
                "option_type": signal.option_type,
                "strike": signal.option_strike,
            }
        )
    except ValueError as exc:
        raise ValueError(
            "Tastytrade options alerts require option_symbol, or expiration, "
            "option_type, and strike fields."
        ) from exc


def check_tastytrade_trading_safety(correlation_id: str) -> bool:
    """Run safety gates that apply before Tastytrade order entry."""
    check_operator_halt(correlation_id)
    check_live_trading_gate(correlation_id)
    _check_tastytrade_daily_loss_limit(correlation_id)
    return True


def _check_tastytrade_daily_loss_limit(correlation_id: str) -> bool:
    """Optional daily-loss guard for Tastytrade using an operator-provided baseline."""
    max_loss_dollars = _env_float("MAX_DAILY_LOSS_DOLLARS", 0.0)
    max_loss_pct = _env_float("MAX_DAILY_LOSS_PCT", 0.0)
    if max_loss_dollars <= 0 and max_loss_pct <= 0:
        return True

    baseline = _env_float("TASTYTRADE_PREVIOUS_NET_LIQUIDATING_VALUE", 0.0)
    if baseline <= 0:
        log_structured(
            logger, logging.WARNING,
            "Tastytrade daily loss limits configured but TASTYTRADE_PREVIOUS_NET_LIQUIDATING_VALUE is missing",
            correlation_id,
        )
        return True

    equity = get_tastytrade_account_equity(get_tastytrade_client())
    daily_loss = max(0.0, baseline - equity)
    daily_loss_pct = (daily_loss / baseline) * 100.0 if baseline else 0.0

    if max_loss_dollars > 0 and daily_loss >= max_loss_dollars:
        raise DailyLossLimitExceededError(
            f"Daily loss limit reached: ${daily_loss:.2f} loss exceeds "
            f"${max_loss_dollars:.2f} limit"
        )
    if max_loss_pct > 0 and daily_loss_pct >= max_loss_pct:
        raise DailyLossLimitExceededError(
            f"Daily loss limit reached: {daily_loss_pct:.2f}% loss exceeds "
            f"{max_loss_pct:.2f}% limit"
        )
    return True


def _env_float(name: str, default: float = 0.0) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default

def _json_response(body: dict, status_code: int) -> func.HttpResponse:
    """Return an ``HttpResponse`` with JSON content type."""
    return func.HttpResponse(
        json.dumps(body),
        status_code=status_code,
        mimetype="application/json",
    )
