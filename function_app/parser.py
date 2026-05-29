"""
Crassus 3.0 -- Webhook content parser.

Parses the multi-line ``content`` field from TradingView webhook alerts
into a structured signal object.

Expected format (whitespace / blank lines tolerated)::

    **New Buy Signal:**
    AAPL 5 Min Candle
    Strategy: bollinger_mean_reversion
    Mode: stock
    Volume: 1234567
    Price: 150.25
    Time: 2024-01-15T10:30:00Z

Required fields: side (inferred from header), ticker, strategy, price.
Optional fields: mode (default ``stock``), volume, time.
Options fields: option_symbol, or expiration + option_type + strike.

Extension points:
  - Add new line patterns by extending the regex set
  - Support additional signal types beyond Buy / Sell
"""

import re
from dataclasses import dataclass
from typing import Optional


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class ParsedSignal:
    """Structured representation of a parsed TradingView webhook signal."""

    ticker: str
    side: str                          # "buy" or "sell"
    strategy: str
    price: float
    mode: str = "stock"                # "stock" or "options"
    volume: Optional[float] = None
    time: Optional[str] = None
    option_symbol: Optional[str] = None
    option_expiration: Optional[str] = None
    option_type: Optional[str] = None
    option_strike: Optional[float] = None


class ParseError(Exception):
    """Raised when webhook content cannot be parsed into a valid signal."""


# ---------------------------------------------------------------------------
# Compiled regex patterns (built once at module load)
# ---------------------------------------------------------------------------

# Side detection: look for "Buy Signal" or "Sell Signal" anywhere in text
_SIDE_RE = re.compile(r"\b(buy|sell)\s+signal\b", re.IGNORECASE)

# Key-value lines: "Label: value" with optional surrounding whitespace
_STRATEGY_RE = re.compile(r"^\s*strategy\s*:\s*(.+)", re.IGNORECASE | re.MULTILINE)
_MODE_RE     = re.compile(r"^\s*mode\s*:\s*(\S+)",   re.IGNORECASE | re.MULTILINE)
_PRICE_RE    = re.compile(r"^\s*price\s*:\s*([\d.]+)", re.IGNORECASE | re.MULTILINE)
_VOLUME_RE   = re.compile(r"^\s*volume\s*:\s*([\d.]+)", re.IGNORECASE | re.MULTILINE)
_TIME_RE     = re.compile(r"^\s*time\s*:\s*(.+)",     re.IGNORECASE | re.MULTILINE)
_OPTION_SYMBOL_RE = re.compile(
    r"^\s*(?:option[_\s-]*symbol|contract[_\s-]*symbol)\s*:\s*(.+)",
    re.IGNORECASE | re.MULTILINE,
)
_OPTION_EXPIRATION_RE = re.compile(
    r"^\s*(?:expiration|option[_\s-]*expiration)\s*:\s*(.+)",
    re.IGNORECASE | re.MULTILINE,
)
_OPTION_TYPE_RE = re.compile(
    r"^\s*(?:option[_\s-]*type|right)\s*:\s*(.+)",
    re.IGNORECASE | re.MULTILINE,
)
_OPTION_STRIKE_RE = re.compile(
    r"^\s*(?:strike|option[_\s-]*strike)\s*:\s*([\d.]+)",
    re.IGNORECASE | re.MULTILINE,
)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def parse_webhook_content(content: str) -> ParsedSignal:
    """Parse TradingView webhook *content* string into a structured signal.

    Args:
        content: The multi-line string from the webhook's ``content`` field.

    Returns:
        A :class:`ParsedSignal` with all extracted fields.

    Raises:
        ParseError: If any required field (side, ticker, strategy, price)
                    is missing or unparseable.
    """
    if not content or not content.strip():
        raise ParseError("Empty webhook content")

    # --- Side (buy / sell) ---
    side_match = _SIDE_RE.search(content)
    if not side_match:
        raise ParseError(
            "Cannot determine side: expected 'Buy Signal' or 'Sell Signal' in content"
        )
    side = side_match.group(1).lower()

    # --- Ticker ---
    ticker = _extract_ticker(content)
    if not ticker:
        raise ParseError("Cannot extract ticker symbol from content")

    # --- Strategy ---
    strategy_match = _STRATEGY_RE.search(content)
    if not strategy_match:
        raise ParseError("Missing 'Strategy:' line in webhook content")
    strategy = strategy_match.group(1).strip().lower()

    # --- Price ---
    price_match = _PRICE_RE.search(content)
    if not price_match:
        raise ParseError("Missing 'Price:' line in webhook content")
    try:
        price = float(price_match.group(1))
    except ValueError:
        raise ParseError(f"Invalid price value: {price_match.group(1)}")

    # --- Mode (optional, default "stock") ---
    mode = "stock"
    mode_match = _MODE_RE.search(content)
    if mode_match:
        mode = mode_match.group(1).strip().lower()
    if mode not in ("stock", "options"):
        raise ParseError(f"Invalid mode '{mode}': expected 'stock' or 'options'")

    # --- Volume (optional) ---
    volume: Optional[float] = None
    volume_match = _VOLUME_RE.search(content)
    if volume_match:
        try:
            volume = float(volume_match.group(1))
        except ValueError:
            pass  # Ignore unparseable volume; it's optional

    # --- Time (optional) ---
    time_str: Optional[str] = None
    time_match = _TIME_RE.search(content)
    if time_match:
        time_str = time_match.group(1).strip()

    option_symbol = _extract_optional_string(_OPTION_SYMBOL_RE, content)
    option_expiration = _extract_optional_string(_OPTION_EXPIRATION_RE, content)
    option_type = _extract_optional_string(_OPTION_TYPE_RE, content)
    option_strike = _extract_optional_float(_OPTION_STRIKE_RE, content)

    return ParsedSignal(
        ticker=ticker,
        side=side,
        strategy=strategy,
        price=price,
        mode=mode,
        volume=volume,
        time=time_str,
        option_symbol=option_symbol,
        option_expiration=option_expiration,
        option_type=option_type,
        option_strike=option_strike,
    )


def parse_webhook_payload(payload: dict) -> ParsedSignal:
    """Parse either the legacy ``content`` payload or direct JSON fields."""
    if not isinstance(payload, dict):
        raise ParseError("Webhook payload must be a JSON object")

    content = payload.get("content")
    if isinstance(content, str) and content.strip():
        return parse_webhook_content(content)

    side = _normalize_side(
        payload.get("side")
        or payload.get("signal")
        or payload.get("action")
    )
    if not side:
        raise ParseError("Missing side: expected 'side', 'signal', or 'action'")

    ticker = _normalize_ticker(payload.get("ticker") or payload.get("symbol"))
    if not ticker:
        raise ParseError("Missing ticker: expected 'ticker' or 'symbol'")

    strategy = str(payload.get("strategy") or "").strip().lower()
    if not strategy:
        raise ParseError("Missing strategy: expected 'strategy'")

    price_value = payload.get("price", payload.get("close"))
    try:
        price = float(price_value)
    except (TypeError, ValueError):
        raise ParseError("Missing or invalid price: expected 'price' or 'close'")

    mode = _normalize_mode(payload.get("mode") or "stock")

    volume = None
    if payload.get("volume") is not None:
        try:
            volume = float(payload.get("volume"))
        except (TypeError, ValueError):
            volume = None

    time_str = None
    if payload.get("time") is not None:
        time_str = str(payload.get("time")).strip()

    option_symbol = _normalize_optional_string(
        payload.get("option_symbol") or payload.get("contract_symbol")
    )
    option_expiration = _normalize_optional_string(
        payload.get("expiration") or payload.get("option_expiration")
    )
    option_type = _normalize_optional_string(payload.get("option_type") or payload.get("right"))
    option_strike = None
    if payload.get("strike") is not None:
        try:
            option_strike = float(payload.get("strike"))
        except (TypeError, ValueError):
            raise ParseError("Invalid option strike: expected numeric 'strike'")

    return ParsedSignal(
        ticker=ticker,
        side=side,
        strategy=strategy,
        price=price,
        mode=mode,
        volume=volume,
        time=time_str,
        option_symbol=option_symbol,
        option_expiration=option_expiration,
        option_type=option_type,
        option_strike=option_strike,
    )


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------

def _extract_ticker(content: str) -> Optional[str]:
    """Extract the ticker symbol from the content.

    Heuristic: scan lines after the signal header for the first word
    that looks like a US equity ticker (1-5 uppercase letters).
    Falls back to the first uppercase word in the entire content.
    """
    lines = content.splitlines()
    found_signal_line = False

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue

        # Skip the signal header line itself
        if _SIDE_RE.search(stripped):
            found_signal_line = True
            continue

        # After the signal line, the next content line should start with ticker
        if found_signal_line:
            # Skip key-value lines (Strategy:, Mode:, etc.)
            if re.match(r"^\s*\w+\s*:", stripped) and not stripped.startswith("*"):
                continue
            match = re.match(r"([A-Z]{1,5})\b", stripped)
            if match:
                return match.group(1)

    # Fallback: first uppercase word in content
    fallback = re.search(r"\b([A-Z]{1,5})\b", content)
    return fallback.group(1) if fallback else None


def _normalize_side(value) -> Optional[str]:
    if value is None:
        return None
    lower = str(value).strip().lower()
    if lower in {"buy", "long"}:
        return "buy"
    if lower in {"sell", "short"}:
        return "sell"
    return None


def _normalize_ticker(value) -> Optional[str]:
    if value is None:
        return None
    ticker = str(value).strip().upper()
    if not ticker:
        return None
    return ticker


def _normalize_mode(value) -> str:
    mode = str(value).strip().lower()
    if mode not in ("stock", "options"):
        raise ParseError(f"Invalid mode '{mode}': expected 'stock' or 'options'")
    return mode


def _extract_optional_string(pattern, content: str) -> Optional[str]:
    match = pattern.search(content)
    if not match:
        return None
    return _normalize_optional_string(match.group(1))


def _extract_optional_float(pattern, content: str) -> Optional[float]:
    match = pattern.search(content)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _normalize_optional_string(value) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
