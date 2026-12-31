"""Live financial & macro API connectors based on ``ohhyeongeun/open-data-api-hub``.

Integrates verified zero-key read-only public APIs directly into ``stabilize``'s
glitch-free incremental DAG, ``IncrMap`` order book, ``AlertRule`` DSL, and
``Tracer`` with zero external dependencies.

Data Contract (aligned with ``open-data-api-hub``):
- Every canonical observation is emitted as a :class:`FeedRow` with
  ``(source, series, period, value, unit, metadata)`` where numeric values are
  preserved as exact decimal strings (or ``None`` if unavailable).
- Provider failures are surfaced transparently via :class:`ProviderStatus` —
  missing or failed responses are never silently replaced with ``0.0`` or
  substituted with another provider.
"""

from __future__ import annotations

import concurrent.futures
import csv
import datetime as dt
import io
import json
import math
import re
import statistics
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from stabilize.alerts import (
    AlertEvaluation,
    AlertRule,
    MetaAlertFinding,
    Metric,
    compile_meta_alerts,
)
from stabilize.cutoff import Cutoff
from stabilize.engine import Incr, Observer, State, Var
from stabilize.incr_map import MapVar
from stabilize.patdiff import format_patdiff
from stabilize.trace import Tracer

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
USER_AGENT = "stabilize/0.3 (open-data-api-hub connector)"
DEFAULT_TIMEOUT_S = 8.0


class FeedError(Exception):
    """Safe, actionable error raised by a remote market or macro data provider."""


class _NoRedirect(HTTPRedirectHandler):
    """Match ``open-data-api-hub`` safety policy: do not follow unexpected redirects."""

    def redirect_request(
        self,
        req: Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> Request | None:
        return None


BytesFetcher = Callable[[str, dict[str, Any] | None], bytes]
JsonFetcher = Callable[[str, dict[str, Any] | None], Any]


def http_get_bytes(
    url: str,
    params: dict[str, Any] | None = None,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = DEFAULT_TIMEOUT_S,
) -> bytes:
    """Fetch bounded raw bytes from an HTTPS financial API without redirects."""
    target = url + ("?" + urlencode(params) if params else "")
    req_headers = {"Accept": "*/*", "User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    try:
        with build_opener(_NoRedirect()).open(
            Request(target, headers=req_headers), timeout=timeout
        ) as resp:
            payload: bytes = resp.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as exc:
        code = exc.code
        exc.close()
        if code == 451:
            raise FeedError("HTTP 451 (provider regional restriction)") from None
        raise FeedError(f"HTTP {code} from provider") from None
    except (URLError, TimeoutError, OSError) as exc:
        raise FeedError(f"Connection failed or timed out ({type(exc).__name__})") from None
    if len(payload) > MAX_RESPONSE_BYTES:
        raise FeedError("Response exceeded 2 MiB safety limit")
    return payload


def http_get_json(
    url: str,
    params: dict[str, Any] | None = None,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = DEFAULT_TIMEOUT_S,
) -> Any:
    """Fetch and parse JSON while preserving finite numeric precision."""
    hdrs = {"Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    raw = http_get_bytes(url, params, headers=hdrs, timeout=timeout)
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError):
        raise FeedError("Provider returned invalid JSON") from None


def _decimal_str(value: Any) -> str | None:
    if value is None or value in ("", ".", "-", "null"):
        return None
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        raise FeedError(f"Provider returned non-numeric value: {value!r}") from None
    if not d.is_finite():
        raise FeedError("Provider returned non-finite number")
    return str(d)


def _float_or_none(value: Any) -> float | None:
    s = _decimal_str(value)
    return float(s) if s is not None else None


@dataclass(frozen=True, slots=True)
class FeedRow:
    """Canonical ``open-data-api-hub`` observation record."""

    source: str
    series: str
    period: str
    value: str | None
    unit: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "series": self.series,
            "period": self.period,
            "value": self.value,
            "unit": self.unit,
            "metadata": self.metadata,
        }


@dataclass(frozen=True, slots=True)
class ProviderStatus:
    """Health and latency report for a single upstream API call."""

    provider: str
    label: str
    endpoint: str
    ok: bool
    latency_ms: float
    fetched_at: str
    row_count: int = 0
    error: str | None = None
    cached: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "label": self.label,
            "endpoint": self.endpoint,
            "ok": self.ok,
            "latency_ms": round(self.latency_ms, 1),
            "fetched_at": self.fetched_at,
            "row_count": self.row_count,
            "error": self.error,
            "cached": self.cached,
        }


@dataclass(frozen=True, slots=True)
class DeribitBookSnapshot:
    """Live Level-2 order book snapshot from Deribit public API."""

    instrument: str
    timestamp: str
    mark_price: float
    index_price: float
    best_bid: float
    best_ask: float
    bids: tuple[tuple[float, float], ...]
    asks: tuple[tuple[float, float], ...]
    funding_8h: float | None
    open_interest: float | None
    row: FeedRow


@dataclass(frozen=True, slots=True)
class DeribitOptionsSnapshot:
    """Live options implied volatility summary from Deribit public API."""

    currency: str
    timestamp: str
    underlying_price: float | None
    atm_iv_pct: float | None
    active_contracts: int
    top_contracts: tuple[dict[str, Any], ...]
    rows: tuple[FeedRow, ...]


# ---------------------------------------------------------------------------
# Provider Clients (aligned with ohhyeongeun/open-data-api-hub)
# ---------------------------------------------------------------------------


def fetch_deribit_orderbook(
    instrument: str = "BTC-PERPETUAL",
    depth: int = 10,
    *,
    fetch_json: JsonFetcher = http_get_json,
) -> DeribitBookSnapshot:
    """Fetch a live Level-2 order book snapshot from Deribit's public REST API."""
    clean_inst = instrument.upper().strip()
    if not re.fullmatch(r"[A-Z0-9_-]{3,40}", clean_inst):
        raise FeedError(f"Invalid Deribit instrument: {instrument!r}")
    clamped_depth = max(1, min(25, depth))
    data = fetch_json(
        "https://www.deribit.com/api/v2/public/get_order_book",
        {"instrument_name": clean_inst, "depth": clamped_depth},
    )
    if not isinstance(data, dict) or data.get("error") or not isinstance(data.get("result"), dict):
        raise FeedError("Deribit rejected order book request")
    res = data["result"]
    ts_ms = int(res["timestamp"])
    ts_iso = dt.datetime.fromtimestamp(ts_ms / 1000.0, dt.timezone.utc).isoformat()
    mark_px = _float_or_none(res.get("mark_price"))
    idx_px = _float_or_none(res.get("index_price"))
    best_bid = _float_or_none(res.get("best_bid_price"))
    best_ask = _float_or_none(res.get("best_ask_price"))
    if mark_px is None or idx_px is None:
        raise FeedError("Deribit order book missing mark_price or index_price")

    bids = tuple(
        (float(lv[0]), float(lv[1]))
        for lv in res.get("bids", [])[:clamped_depth]
        if isinstance(lv, list) and len(lv) >= 2 and float(lv[1]) > 0
    )
    asks = tuple(
        (float(lv[0]), float(lv[1]))
        for lv in res.get("asks", [])[:clamped_depth]
        if isinstance(lv, list) and len(lv) >= 2 and float(lv[1]) > 0
    )
    bb = best_bid if best_bid is not None else (bids[0][0] if bids else mark_px)
    ba = best_ask if best_ask is not None else (asks[0][0] if asks else mark_px)

    canonical = FeedRow(
        source="deribit",
        series=clean_inst,
        period=ts_iso,
        value=_decimal_str(res.get("mark_price")),
        unit="USD",
        metadata={
            "instrument_type": "perpetual",
            "index_price": _decimal_str(res.get("index_price")),
            "best_bid": _decimal_str(bb),
            "best_ask": _decimal_str(ba),
            "funding_8h": _decimal_str(res.get("funding_8h")),
            "open_interest": _decimal_str(res.get("open_interest")),
            "depth_levels": len(bids) + len(asks),
        },
    )
    return DeribitBookSnapshot(
        instrument=clean_inst,
        timestamp=ts_iso,
        mark_price=mark_px,
        index_price=idx_px,
        best_bid=bb,
        best_ask=ba,
        bids=bids,
        asks=asks,
        funding_8h=_float_or_none(res.get("funding_8h")),
        open_interest=_float_or_none(res.get("open_interest")),
        row=canonical,
    )


def _extract_strike(instrument_name: str) -> float | None:
    parts = instrument_name.split("-")
    if len(parts) >= 4:
        try:
            return float(parts[2])
        except ValueError:
            return None
    return None


def fetch_deribit_options_summary(
    currency: str = "BTC",
    *,
    fetch_json: JsonFetcher = http_get_json,
) -> DeribitOptionsSnapshot:
    """Fetch live options book summary (exact ``open-data-api-hub`` Deribit endpoint)."""
    ccy = currency.upper().strip()
    if ccy not in ("BTC", "ETH"):
        raise FeedError(f"Unsupported Deribit currency: {currency!r}")
    data = fetch_json(
        "https://www.deribit.com/api/v2/public/get_book_summary_by_currency",
        {"currency": ccy, "kind": "option"},
    )
    if not isinstance(data, dict) or data.get("error") or not isinstance(data.get("result"), list):
        raise FeedError("Deribit rejected options summary request")

    items = data["result"]
    if not items:
        raise FeedError("Deribit returned zero option contracts")

    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    atm_candidates: list[tuple[float, float, float]] = []  # (moneyness_dist, mark_iv, underlying)
    liquid_contracts: list[dict[str, Any]] = []
    canonical_rows: list[FeedRow] = []

    for r in items:
        if not isinstance(r, dict):
            continue
        name = str(r.get("instrument_name", ""))
        if not re.fullmatch(r"[A-Z0-9_.-]{1,80}", name):
            continue
        underlying = _float_or_none(r.get("underlying_price"))
        mark_iv = _float_or_none(r.get("mark_iv"))
        oi = _float_or_none(r.get("open_interest")) or 0.0
        strike = _extract_strike(name)
        if underlying and underlying > 0 and mark_iv and 1.0 <= mark_iv <= 300.0 and strike:
            dist = abs(strike - underlying) / underlying
            if oi > 0 or dist < 0.08:
                atm_candidates.append((dist, mark_iv, underlying))
        liquid_contracts.append(
            {
                "instrument_name": name,
                "underlying_price": round(underlying, 2) if underlying is not None else None,
                "mark_price": _float_or_none(r.get("mark_price")),
                "mark_iv": round(mark_iv, 2) if mark_iv is not None else None,
                "bid_price": _float_or_none(r.get("bid_price")),
                "ask_price": _float_or_none(r.get("ask_price")),
                "open_interest": round(oi, 1),
                "quote_currency": str(r.get("quote_currency", ccy)),
                "creation_timestamp": r.get("creation_timestamp"),
            }
        )

    atm_candidates.sort(key=lambda t: t[0])
    top_atm = atm_candidates[:7]
    atm_iv = round(statistics.median(c[1] for c in top_atm), 2) if top_atm else None
    underlying_px = round(statistics.median(c[2] for c in top_atm), 2) if top_atm else None

    liquid_contracts.sort(key=lambda c: float(c.get("open_interest") or 0.0), reverse=True)
    top_five = liquid_contracts[:5]

    for c in top_five:
        ts_val = c.get("creation_timestamp")
        ts_str = (
            dt.datetime.fromtimestamp(int(ts_val) / 1000.0, dt.timezone.utc).isoformat()
            if ts_val
            else now_iso
        )
        canonical_rows.append(
            FeedRow(
                source="deribit",
                series=str(c["instrument_name"]),
                period=ts_str,
                value=_decimal_str(c.get("mark_price")),
                unit=str(c.get("quote_currency", ccy)),
                metadata={
                    "instrument_type": "option",
                    "base_currency": ccy,
                    "implied_volatility_pct": _decimal_str(c.get("mark_iv")),
                    "open_interest_provider_units": _decimal_str(c.get("open_interest")),
                    "scope": "crypto derivatives",
                },
            )
        )

    return DeribitOptionsSnapshot(
        currency=ccy,
        timestamp=canonical_rows[0].period if canonical_rows else now_iso,
        underlying_price=underlying_px,
        atm_iv_pct=atm_iv,
        active_contracts=len(liquid_contracts),
        top_contracts=tuple(
            {k: v for k, v in c.items() if k != "creation_timestamp"} for c in top_five
        ),
        rows=tuple(canonical_rows),
    )


def fetch_nyfed_effr(*, fetch_json: JsonFetcher = http_get_json) -> FeedRow:
    """Fetch the latest NY Fed Effective Federal Funds Rate (EFFR)."""
    data = fetch_json("https://markets.newyorkfed.org/api/rates/unsecured/effr/last/1.json", None)
    rates = data.get("refRates") if isinstance(data, dict) else None
    if not isinstance(rates, list) or not rates:
        raise FeedError("NY Fed returned no EFFR observations")
    rec = rates[0]
    return FeedRow(
        source="nyfed",
        series="EFFR",
        period=str(rec["effectiveDate"]),
        value=_decimal_str(rec.get("percentRate")),
        unit="%",
        metadata={
            "volume_billions": _decimal_str(rec.get("volumeInBillions")),
            "target_from": _decimal_str(rec.get("targetRateFrom")),
            "target_to": _decimal_str(rec.get("targetRateTo")),
        },
    )


def _parse_csv_rows(raw: bytes) -> list[dict[str, str]]:
    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    return list(reader)


def fetch_ecb_fx(
    currency: str = "USD",
    *,
    fetch_bytes: BytesFetcher = http_get_bytes,
) -> FeedRow:
    """Fetch the latest ECB reference exchange rate ``{currency}/EUR``."""
    ccy = currency.upper().strip()
    if not re.fullmatch(r"[A-Z]{3}", ccy):
        raise FeedError(f"Invalid currency code: {currency!r}")
    code = f"D.{ccy}.EUR.SP00.A"
    raw = fetch_bytes(
        f"https://data-api.ecb.europa.eu/service/data/EXR/{code}",
        {"lastNObservations": 1, "format": "csvdata"},
    )
    rows = _parse_csv_rows(raw)
    if not rows:
        raise FeedError(f"ECB returned no observations for {code}")
    rec = rows[-1]
    return FeedRow(
        source="ecb",
        series=code,
        period=str(rec["TIME_PERIOD"]),
        value=_decimal_str(rec.get("OBS_VALUE")),
        unit=f"{ccy}/EUR",
        metadata={"currency": ccy, "denom": "EUR"},
    )


def fetch_ecb_yield(
    maturity: str = "10Y",
    *,
    fetch_bytes: BytesFetcher = http_get_bytes,
) -> FeedRow:
    """Fetch the latest Eurozone AAA Government Nominal Spot Yield from ECB."""
    mat = maturity.upper().strip()
    if not re.fullmatch(r"(?:[1-9]|[12][0-9]|30)Y", mat):
        raise FeedError(f"Invalid ECB yield maturity: {maturity!r}")
    code = f"B.U2.EUR.4F.G_N_A.SV_C_YM.SR_{mat}"
    raw = fetch_bytes(
        f"https://data-api.ecb.europa.eu/service/data/YC/{code}",
        {"lastNObservations": 1, "format": "csvdata"},
    )
    rows = _parse_csv_rows(raw)
    if not rows:
        raise FeedError(f"ECB returned no yield observations for {code}")
    rec = rows[-1]
    return FeedRow(
        source="ecb-yield",
        series=f"EUR_AAA_{mat}",
        period=str(rec["TIME_PERIOD"]),
        value=_decimal_str(rec.get("OBS_VALUE")),
        unit="% p.a.",
        metadata={"ecb_key": code, "curve": "EUR AAA government nominal spot"},
    )


def fetch_boc_fx(
    series: str = "FXUSDCAD",
    *,
    fetch_json: JsonFetcher = http_get_json,
) -> FeedRow:
    """Fetch the latest Bank of Canada Valet exchange rate observation."""
    code = series.upper().strip()
    if not re.fullmatch(r"[A-Z0-9_-]{3,32}", code):
        raise FeedError(f"Invalid Bank of Canada series: {series!r}")
    data = fetch_json(
        f"https://www.bankofcanada.ca/valet/observations/{code}/json",
        {"recent": 1},
    )
    obs = data.get("observations") if isinstance(data, dict) else None
    if not isinstance(obs, list) or not obs:
        raise FeedError(f"Bank of Canada returned no observations for {code}")
    rec = obs[-1]
    detail = data.get("seriesDetail", {}).get(code, {})
    val_obj = rec.get(code, {})
    raw_val = val_obj.get("v") if isinstance(val_obj, dict) else None
    return FeedRow(
        source="boc",
        series=code,
        period=str(rec["d"]),
        value=_decimal_str(raw_val),
        unit="CAD/USD" if code == "FXUSDCAD" else None,
        metadata={"label": str(detail.get("label", code))},
    )


def fetch_binance_futures_ticker(
    symbol: str = "BTCUSDT",
    *,
    fetch_json: JsonFetcher = http_get_json,
) -> FeedRow:
    """Fetch a live Binance USD-M Futures 24h ticker (honors regional restrictions)."""
    sym = symbol.upper().strip()
    if not re.fullmatch(r"[A-Z0-9]{3,24}", sym):
        raise FeedError(f"Invalid Binance futures symbol: {symbol!r}")
    data = fetch_json("https://fapi.binance.com/fapi/v1/ticker/24hr", {"symbol": sym})
    if not isinstance(data, dict) or data.get("symbol") != sym:
        raise FeedError("Binance rejected or did not recognize symbol")
    close_dt = dt.datetime.fromtimestamp(int(data["closeTime"]) / 1000.0, dt.timezone.utc)
    unit = "USDT" if sym.endswith("USDT") else ("USDC" if sym.endswith("USDC") else None)
    return FeedRow(
        source="binance",
        series=sym,
        period=close_dt.isoformat(),
        value=_decimal_str(data.get("lastPrice")),
        unit=unit,
        metadata={
            "instrument": "USD-M futures",
            "price_change_pct": _decimal_str(data.get("priceChangePercent")),
            "quote_volume": _decimal_str(data.get("quoteVolume")),
        },
    )


# ---------------------------------------------------------------------------
# Lightweight Black-Scholes Helper (zero external deps)
# ---------------------------------------------------------------------------


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


@dataclass(frozen=True, slots=True)
class LiveGreeks:
    price: float
    delta: float
    gamma: float
    vega: float
    position_value: float


def _bs_greeks(
    spot: float,
    strike: float,
    tau: float,
    rate: float,
    vol: float,
    qty: float,
    is_call: bool,
) -> LiveGreeks:
    s = max(spot, 1e-6)
    k = max(strike, 1e-6)
    t = max(tau, 1e-6)
    sig = max(vol, 1e-4)
    sqrt_t = math.sqrt(t)
    d1 = (math.log(s / k) + (rate + 0.5 * sig * sig) * t) / (sig * sqrt_t)
    d2 = d1 - sig * sqrt_t
    disc = math.exp(-rate * t)
    if is_call:
        price = s * _norm_cdf(d1) - k * disc * _norm_cdf(d2)
        delta = _norm_cdf(d1)
    else:
        price = k * disc * _norm_cdf(-d2) - s * _norm_cdf(-d1)
        delta = _norm_cdf(d1) - 1.0
    pdf = _norm_pdf(d1)
    gamma = pdf / (s * sig * sqrt_t)
    vega = s * pdf * sqrt_t * 0.01
    return LiveGreeks(
        price=price,
        delta=delta * qty,
        gamma=gamma * qty,
        vega=vega * qty,
        position_value=price * qty,
    )


# ---------------------------------------------------------------------------
# Live Incremental Market Feed Engine
# ---------------------------------------------------------------------------


class SharedMacroCache:
    """Thread-safe TTL cache for slow-moving daily central bank macro APIs."""

    def __init__(self, ttl_s: float = 600.0) -> None:
        self.ttl_s = max(5.0, ttl_s)
        self._lock = threading.Lock()
        self._fetched_mono: float | None = None
        self._rows: dict[str, FeedRow] = {}
        self._statuses: dict[str, ProviderStatus] = {}

    def is_fresh(self) -> bool:
        with self._lock:
            return (
                self._fetched_mono is not None
                and (time.monotonic() - self._fetched_mono) < self.ttl_s
            )

    def snapshot(self) -> tuple[dict[str, FeedRow], dict[str, ProviderStatus]]:
        with self._lock:
            return dict(self._rows), dict(self._statuses)

    def update(
        self,
        rows: dict[str, FeedRow],
        statuses: dict[str, ProviderStatus],
    ) -> None:
        with self._lock:
            self._rows.update(rows)
            self._statuses.update(statuses)
            if rows:
                self._fetched_mono = time.monotonic()


class LiveMarketFeedEngine:
    """Connects live ``open-data-api-hub`` feeds into a ``stabilize`` DAG + ``IncrMap``.

    On every :meth:`poll` tick:
    1. Fetches real-time Deribit order books (BTC & ETH) and BTC options IV in
       parallel alongside cached central bank macro benchmarks (NY Fed EFFR,
       ECB USD/KRW/JPY FX & 10Y yield, BoC USD/CAD) and optional Binance futures.
    2. Applies only changed L2 order book levels to ``MapVar`` so ``IncrMap``
       recomputes strictly in :math:`O(|\\Delta|)`.
    3. Commits spot prices (protected by configurable epsilon ``Cutoff``),
       live IV (driving dynamic ``bind`` volatility regime), NY Fed EFFR rate,
       and ECB ``USD/KRW`` cross rate into ``State``.
    4. Runs ``state.stabilize()`` + ``state.check_invariants()``, evaluates
       compiled HeraclesQL-style alert rules + Meta-Alerts, and emits a
       Patience Diff against the previous live tick.
    """

    def __init__(
        self,
        *,
        instrument: str = "BTC-PERPETUAL",
        cutoff_usd: float = 5.0,
        macro_ttl_s: float = 600.0,
        macro_cache: SharedMacroCache | None = None,
        fetch_json: JsonFetcher = http_get_json,
        fetch_bytes: BytesFetcher = http_get_bytes,
    ) -> None:
        self._fetch_json = fetch_json
        self._fetch_bytes = fetch_bytes
        self.instrument = (
            instrument
            if instrument in ("BTC-PERPETUAL", "ETH-PERPETUAL")
            else "BTC-PERPETUAL"
        )
        self.cutoff_usd = max(0.0, cutoff_usd)
        self.macro_ttl_s = max(5.0, macro_ttl_s)
        self._macro_cache = (
            macro_cache if macro_cache is not None else SharedMacroCache(ttl_s=self.macro_ttl_s)
        )

        self.tracer = Tracer(max_cycles=64)
        self.state = State(tracer=self.tracer)

        # Incremental market input Vars (anchored once first live tick arrives)
        self.btc_spot: Var[float] = self.state.var(0.0, label="live:btc_spot")
        self.eth_spot: Var[float] = self.state.var(0.0, label="live:eth_spot")
        self.btc_strike: Var[float] = self.state.var(50000.0, label="live:btc_strike")
        self.eth_strike: Var[float] = self.state.var(2000.0, label="live:eth_strike")
        self.btc_iv_pct: Var[float] = self.state.var(50.0, label="live:btc_atm_iv")
        self.effr_pct: Var[float] = self.state.var(4.0, label="live:nyfed_effr")
        self.usd_krw: Var[float] = self.state.var(1400.0, label="live:ecb_usdkrw")
        self.spread_bps_var: Var[float] = self.state.var(0.0, label="live:spread_bps")
        self.tick_seq_var: Var[int] = self.state.var(0, label="live:tick_seq")

        # Cutoff-gated spot feeds
        self.btc_spot_clean = self.btc_spot.watch().map(
            lambda x: x,
            cutoff=Cutoff.abs_tol(self.cutoff_usd),
            label="btc_spot_cutoff",
        )
        self.eth_spot_clean = self.eth_spot.watch().map(
            lambda x: x,
            cutoff=Cutoff.abs_tol(max(0.25, self.cutoff_usd * 0.05)),
            label="eth_spot_cutoff",
        )
        self.rate_dec = self.effr_pct.watch().map(
            lambda r: r / 100.0,
            cutoff=Cutoff.abs_tol(1e-6),
            label="risk_free_rate",
        )

        # Dynamic bind regime driven by real Deribit ATM implied volatility
        self.vol_regime = self.btc_iv_pct.watch().map(
            lambda iv: "HIGH_VOL" if iv >= 60.0 else "NORMAL",
            label="iv_regime",
        )

        def _vol_model(regime: str) -> Incr[float]:
            if regime == "HIGH_VOL":
                return self.btc_iv_pct.watch().map(
                    lambda iv: min(2.5, (iv / 100.0) * 1.05),
                    cutoff=Cutoff.abs_tol(1e-4),
                    label="high_vol_surface",
                )
            return self.btc_iv_pct.watch().map(
                lambda iv: max(0.05, iv / 100.0),
                cutoff=Cutoff.abs_tol(1e-4),
                label="normal_vol_surface",
            )

        self.effective_vol = self.state.bind(
            self.vol_regime, _vol_model, label="effective_iv_bind"
        )

        # Shared (rate, effective_vol) tuple node reused across option branches
        self.rate_vol_pair = self.state.map2(
            self.rate_dec,
            self.effective_vol,
            lambda r, v: (r, v),
            label="rate_vol_pair",
        )

        # Live Black-Scholes Greeks on 0.5 BTC ATM Call + 5 ETH ATM Put (30D maturity)
        self.btc_call = self.state.map3(
            self.btc_spot_clean,
            self.btc_strike.watch(),
            self.rate_vol_pair,
            lambda s, k, rv: _bs_greeks(s, k, 30.0 / 365.0, rv[0], rv[1], 0.5, True),
            label="BS:BTC_30D_CALL",
        )
        self.eth_put = self.state.map3(
            self.eth_spot_clean,
            self.eth_strike.watch(),
            self.rate_vol_pair,
            lambda s, k, rv: _bs_greeks(s, k, 30.0 / 365.0, rv[0], rv[1] * 1.08, 5.0, False),
            label="BS:ETH_30D_PUT",
        )
        self.portfolio_pv_usd = self.state.map2(
            self.btc_call,
            self.eth_put,
            lambda a, b: round(a.position_value + b.position_value, 2),
            cutoff=Cutoff.abs_tol(0.01),
            label="portfolio_pv_usd",
        )
        self.portfolio_pv_krw = self.state.map2(
            self.portfolio_pv_usd,
            self.usd_krw.watch(),
            lambda usd, fx: round(usd * fx, 0),
            cutoff=Cutoff.abs_tol(1.0),
            label="portfolio_pv_krw",
        )
        self.btc_delta_usd = self.state.map2(
            self.btc_call,
            self.btc_spot_clean,
            lambda bc, bs: bc.delta * bs,
            label="btc_delta_usd",
        )
        self.eth_delta_usd = self.state.map2(
            self.eth_put,
            self.eth_spot_clean,
            lambda ep, es: ep.delta * es,
            label="eth_delta_usd",
        )
        self.portfolio_delta_usd = self.state.map2(
            self.btc_delta_usd,
            self.eth_delta_usd,
            lambda b, e: round(b + e, 2),
            label="net_delta_usd",
        )

        # Live L2 Order Book backed by O(|delta|) IncrMap
        self.map_evals = 0
        self.last_tick_map_evals = 0
        self.bids_map: MapVar[float, float] = MapVar(self.state, {}, label="live_bids")
        self.asks_map: MapVar[float, float] = MapVar(self.state, {}, label="live_asks")

        def _level_notional(px: float, qty: float) -> float:
            self.map_evals += 1
            # Deribit perpetual contract amounts are quoted in USD notional
            return round(qty, 2)

        self.bid_notional = self.bids_map.watch().map_values(
            _level_notional, label="live_bid_notional"
        ).unordered_fold(
            init=0.0,
            add=lambda acc, _px, v: acc + v,
            remove=lambda acc, _px, v: acc - v,
            cutoff=Cutoff.abs_tol(1e-3),
            label="total_bid_depth_usd",
        )
        self.ask_notional = self.asks_map.watch().map_values(
            _level_notional, label="live_ask_notional"
        ).unordered_fold(
            init=0.0,
            add=lambda acc, _px, v: acc + v,
            remove=lambda acc, _px, v: acc - v,
            cutoff=Cutoff.abs_tol(1e-3),
            label="total_ask_depth_usd",
        )
        self.book_imbalance = self.state.map2(
            self.bid_notional,
            self.ask_notional,
            lambda b, a: round((b - a) / (b + a), 4) if (b + a) > 0 else 0.0,
            cutoff=Cutoff.abs_tol(1e-4),
            label="live_book_imbalance",
        )

        # Live HeraclesQL-style Alert DSL + Meta-Alerts compiled directly into the SAME DAG
        alert_signals: dict[str, Incr[float]] = {
            "btc_iv_pct": self.btc_iv_pct.watch(),
            "imbalance": self.book_imbalance,
            "spread_bps": self.spread_bps_var.watch(),
            "effr_pct": self.effr_pct.watch(),
        }
        live_rules = [
            AlertRule(
                name="live_iv_regime_high",
                expr=Metric("btc_iv_pct") >= 60.0,
                severity="warning",
                for_cycles=1,
            ),
            AlertRule(
                name="live_book_skew",
                expr=Metric("imbalance").abs() > 0.45,
                severity="warning",
                for_cycles=2,
            ),
            AlertRule(
                name="live_spread_wide",
                expr=Metric("spread_bps") > 1.5,
                severity="critical",
                for_cycles=1,
            ),
        ]
        compiled_alerts = [
            r.compile(self.state, alert_signals, tick_clock=self.tick_seq_var.watch())
            for r in live_rules
        ]
        self.meta_alerts_node = compile_meta_alerts(
            self.state, compiled_alerts, flap_threshold=3, storm_streak=4
        )

        # Observers
        self.obs_regime = self.state.observe(self.vol_regime)
        self.obs_vol = self.state.observe(self.effective_vol)
        self.obs_btc_call = self.state.observe(self.btc_call)
        self.obs_eth_put = self.state.observe(self.eth_put)
        self.obs_pv_usd = self.state.observe(self.portfolio_pv_usd)
        self.obs_pv_krw = self.state.observe(self.portfolio_pv_krw)
        self.obs_delta_usd = self.state.observe(self.portfolio_delta_usd)
        self.obs_bid_depth = self.state.observe(self.bid_notional)
        self.obs_ask_depth = self.state.observe(self.ask_notional)
        self.obs_imbalance = self.state.observe(self.book_imbalance)
        self.obs_alerts: list[Observer[AlertEvaluation]] = [
            self.state.observe(n) for n in compiled_alerts
        ]
        self.obs_meta: Observer[list[MetaAlertFinding]] = self.state.observe(
            self.meta_alerts_node
        )

        # Runtime state & macro cache
        self._anchored = False
        self._macro_fetched_mono: float | None = None
        self._cached_macro_rows: dict[str, FeedRow] = {}
        self._cached_macro_statuses: dict[str, ProviderStatus] = {}
        self._last_statuses: list[ProviderStatus] = []
        self._last_rows: list[FeedRow] = []
        self._last_btc_book: DeribitBookSnapshot | None = None
        self._last_eth_book: DeribitBookSnapshot | None = None
        self._last_options: DeribitOptionsSnapshot | None = None
        self._last_binance_row: FeedRow | None = None
        self._last_poll_at: str | None = None
        self._last_poll_ms: float = 0.0
        self._prev_snapshot_text: str = ""
        self._last_diff: str = ""
        self._last_changed_levels: int = 0
        self._last_total_levels: int = 0
        self.history: list[dict[str, Any]] = []

        self.last_note = "Ready to connect live open-data-api-hub feeds."
        self.last_note_key = "note.live.ready"
        self.last_note_params: dict[str, Any] = {}

    def _sync_map_delta(
        self, target: MapVar[float, float], levels: tuple[tuple[float, float], ...]
    ) -> int:
        """Apply only exact key additions/removals/modifications to ``MapVar``."""
        incoming = dict(levels)
        changed = 0
        for stale_px in list(target.data.keys()):
            if stale_px not in incoming:
                target.remove(stale_px)
                changed += 1
        for px, qty in incoming.items():
            cur = target.get(px)
            if cur is None or abs(cur - qty) > 1e-9:
                target.set(px, qty)
                changed += 1
        return changed

    def _snapshot_text(self) -> str:
        active_book = (
            self._last_btc_book if self.instrument == "BTC-PERPETUAL" else self._last_eth_book
        )
        bb = active_book.best_bid if active_book else 0.0
        ba = active_book.best_ask if active_book else 0.0
        return "\n".join(
            [
                f"tick: {self.tick_seq_var.value}",
                f"instrument: {self.instrument}",
                f"btc_mark: ${self.btc_spot.value:,.2f}",
                f"eth_mark: ${self.eth_spot.value:,.2f}",
                f"btc_atm_iv: {self.btc_iv_pct.value:.2f}% ({self.obs_regime.value()})",
                f"nyfed_effr: {self.effr_pct.value:.2f}%",
                f"ecb_usdkrw: {self.usd_krw.value:,.2f}",
                f"bbo: ${bb:,.2f} / ${ba:,.2f} ({self.spread_bps_var.value:.3f} bps)",
                f"imbalance: {self.obs_imbalance.value():+.4f}",
                f"portfolio_pv_usd: ${self.obs_pv_usd.value():,.2f}",
                f"portfolio_pv_krw: ₩{self.obs_pv_krw.value():,.0f}",
                f"net_delta_usd: ${self.obs_delta_usd.value():+,.2f}",
            ]
        )

    def _call_provider(
        self,
        provider: str,
        label: str,
        endpoint: str,
        fn: Callable[[], Any],
        count_fn: Callable[[Any], int],
    ) -> tuple[Any | None, ProviderStatus]:
        t0 = time.perf_counter()
        ts = dt.datetime.now(dt.timezone.utc).isoformat()
        try:
            res = fn()
            dur_ms = (time.perf_counter() - t0) * 1000.0
            return res, ProviderStatus(
                provider=provider,
                label=label,
                endpoint=endpoint,
                ok=True,
                latency_ms=dur_ms,
                fetched_at=ts,
                row_count=count_fn(res),
            )
        except Exception as exc:
            dur_ms = (time.perf_counter() - t0) * 1000.0
            return None, ProviderStatus(
                provider=provider,
                label=label,
                endpoint=endpoint,
                ok=False,
                latency_ms=dur_ms,
                fetched_at=ts,
                row_count=0,
                error=str(exc),
            )

    def poll(
        self,
        *,
        instrument: str | None = None,
        cutoff_usd: float | None = None,
        include_binance: bool = True,
        force_macro: bool = False,
    ) -> dict[str, Any]:
        """Pull live data concurrently from ``open-data-api-hub`` APIs and stabilize."""
        t_start = time.perf_counter()
        if instrument in ("BTC-PERPETUAL", "ETH-PERPETUAL") and instrument != self.instrument:
            self.instrument = instrument
        if cutoff_usd is not None:
            new_tol = max(0.0, float(cutoff_usd))
            if abs(new_tol - self.cutoff_usd) > 1e-12:
                self.cutoff_usd = new_tol
                self.btc_spot_clean.set_cutoff(Cutoff.abs_tol(self.cutoff_usd))
                self.eth_spot_clean.set_cutoff(Cutoff.abs_tol(max(0.25, self.cutoff_usd * 0.05)))

        need_macro = force_macro or not self._macro_cache.is_fresh()

        tasks: dict[str, tuple[str, str, Callable[[], Any], Callable[[Any], int]]] = {
            "deribit_btc": (
                "Deribit BTC-PERPETUAL L2",
                "deribit.com/api/v2/public/get_order_book",
                lambda: fetch_deribit_orderbook(
                    "BTC-PERPETUAL", depth=10, fetch_json=self._fetch_json
                ),
                lambda s: len(s.bids) + len(s.asks),
            ),
            "deribit_eth": (
                "Deribit ETH-PERPETUAL L2",
                "deribit.com/api/v2/public/get_order_book",
                lambda: fetch_deribit_orderbook(
                    "ETH-PERPETUAL", depth=10, fetch_json=self._fetch_json
                ),
                lambda s: len(s.bids) + len(s.asks),
            ),
            "deribit_opt": (
                "Deribit BTC Options IV",
                "deribit.com/api/v2/public/get_book_summary_by_currency",
                lambda: fetch_deribit_options_summary("BTC", fetch_json=self._fetch_json),
                lambda s: s.active_contracts,
            ),
        }
        if include_binance:
            tasks["binance"] = (
                "Binance USD-M BTCUSDT",
                "fapi.binance.com/fapi/v1/ticker/24hr",
                lambda: fetch_binance_futures_ticker("BTCUSDT", fetch_json=self._fetch_json),
                lambda _r: 1,
            )

        if need_macro:
            tasks["nyfed"] = (
                "NY Fed EFFR",
                "markets.newyorkfed.org/api/rates/unsecured/effr",
                lambda: fetch_nyfed_effr(fetch_json=self._fetch_json),
                lambda _r: 1,
            )
            tasks["ecb_usd"] = (
                "ECB USD/EUR FX",
                "data-api.ecb.europa.eu/service/data/EXR",
                lambda: fetch_ecb_fx("USD", fetch_bytes=self._fetch_bytes),
                lambda _r: 1,
            )
            tasks["ecb_krw"] = (
                "ECB KRW/EUR FX",
                "data-api.ecb.europa.eu/service/data/EXR",
                lambda: fetch_ecb_fx("KRW", fetch_bytes=self._fetch_bytes),
                lambda _r: 1,
            )
            tasks["ecb_jpy"] = (
                "ECB JPY/EUR FX",
                "data-api.ecb.europa.eu/service/data/EXR",
                lambda: fetch_ecb_fx("JPY", fetch_bytes=self._fetch_bytes),
                lambda _r: 1,
            )
            tasks["ecb_yield"] = (
                "ECB AAA 10Y Yield",
                "data-api.ecb.europa.eu/service/data/YC",
                lambda: fetch_ecb_yield("10Y", fetch_bytes=self._fetch_bytes),
                lambda _r: 1,
            )
            tasks["boc"] = (
                "Bank of Canada USD/CAD",
                "bankofcanada.ca/valet/observations/FXUSDCAD",
                lambda: fetch_boc_fx("FXUSDCAD", fetch_json=self._fetch_json),
                lambda _r: 1,
            )

        results: dict[str, Any] = {}
        statuses: dict[str, ProviderStatus] = {}

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(tasks)) as pool:
            fut_map = {
                pool.submit(self._call_provider, k, lbl, ep, fn, cnt): k
                for k, (lbl, ep, fn, cnt) in tasks.items()
            }
            for fut in concurrent.futures.as_completed(fut_map):
                k = fut_map[fut]
                val, st = fut.result()
                results[k] = val
                statuses[k] = st

        # Update or read shared macro cache
        macro_keys = ("nyfed", "ecb_usd", "ecb_krw", "ecb_jpy", "ecb_yield", "boc")
        if need_macro:
            fresh_rows: dict[str, FeedRow] = {}
            fresh_statuses: dict[str, ProviderStatus] = {}
            for mk in macro_keys:
                if mk in statuses:
                    fresh_statuses[mk] = statuses[mk]
                    if results.get(mk) is not None:
                        fresh_rows[mk] = results[mk]
            self._macro_cache.update(fresh_rows, fresh_statuses)
        cached_rows, cached_statuses = self._macro_cache.snapshot()
        self._cached_macro_rows = cached_rows
        self._cached_macro_statuses = cached_statuses
        if not need_macro:
            for mk in macro_keys:
                cached_st = cached_statuses.get(mk)
                if cached_st is not None:
                    statuses[mk] = ProviderStatus(
                        provider=cached_st.provider,
                        label=cached_st.label,
                        endpoint=cached_st.endpoint,
                        ok=cached_st.ok,
                        latency_ms=0.0,
                        fetched_at=cached_st.fetched_at,
                        row_count=cached_st.row_count,
                        error=cached_st.error,
                        cached=True,
                    )

        # Apply live market data into stabilize Vars & MapVars
        btc_book: DeribitBookSnapshot | None = results.get("deribit_btc")
        eth_book: DeribitBookSnapshot | None = results.get("deribit_eth")
        opt_snap: DeribitOptionsSnapshot | None = results.get("deribit_opt")
        bin_row: FeedRow | None = results.get("binance")

        if btc_book is not None:
            self._last_btc_book = btc_book
            self.btc_spot.set(btc_book.mark_price)
            if not self._anchored:
                self.btc_strike.set(round(btc_book.mark_price / 500.0) * 500.0)
        if eth_book is not None:
            self._last_eth_book = eth_book
            self.eth_spot.set(eth_book.mark_price)
            if not self._anchored:
                self.eth_strike.set(round(eth_book.mark_price / 50.0) * 50.0)
        if btc_book is not None and eth_book is not None:
            self._anchored = True

        if opt_snap is not None:
            self._last_options = opt_snap
            if opt_snap.atm_iv_pct is not None:
                self.btc_iv_pct.set(opt_snap.atm_iv_pct)

        if include_binance:
            self._last_binance_row = bin_row

        # Macro rates into DAG
        nyfed_row = self._cached_macro_rows.get("nyfed")
        if nyfed_row and nyfed_row.value is not None:
            self.effr_pct.set(float(nyfed_row.value))

        ecb_usd = self._cached_macro_rows.get("ecb_usd")
        ecb_krw = self._cached_macro_rows.get("ecb_krw")
        if ecb_usd and ecb_usd.value and ecb_krw and ecb_krw.value:
            usd_per_eur = float(ecb_usd.value)
            krw_per_eur = float(ecb_krw.value)
            if usd_per_eur > 0:
                self.usd_krw.set(round(krw_per_eur / usd_per_eur, 2))

        # Sync active L2 order book into IncrMap (strictly O(|delta|))
        active_book = (
            self._last_btc_book if self.instrument == "BTC-PERPETUAL" else self._last_eth_book
        )
        before_evals = self.map_evals
        changed_levels = 0
        if active_book is not None:
            changed_levels += self._sync_map_delta(self.bids_map, active_book.bids)
            changed_levels += self._sync_map_delta(self.asks_map, active_book.asks)
            mid = 0.5 * (active_book.best_bid + active_book.best_ask)
            spread_bps = (
                round(((active_book.best_ask - active_book.best_bid) / mid) * 10000.0, 4)
                if mid > 0
                else 0.0
            )
            self.spread_bps_var.set(spread_bps)

        self.tick_seq_var.set(self.tick_seq_var.value + 1)
        self.state.stabilize()
        self.state.check_invariants()

        self.last_tick_map_evals = self.map_evals - before_evals
        self._last_changed_levels = changed_levels
        self._last_total_levels = len(self.bids_map) + len(self.asks_map)
        self._last_poll_at = dt.datetime.now(dt.timezone.utc).isoformat()
        self._last_poll_ms = (time.perf_counter() - t_start) * 1000.0

        # Ordered provider status list & canonical open-data-api-hub FeedRows
        order = [
            "deribit_btc",
            "deribit_eth",
            "deribit_opt",
            "nyfed",
            "ecb_usd",
            "ecb_krw",
            "ecb_jpy",
            "ecb_yield",
            "boc",
            "binance",
        ]
        self._last_statuses = [statuses[k] for k in order if k in statuses]

        rows: list[FeedRow] = []
        if self._last_btc_book is not None:
            rows.append(self._last_btc_book.row)
        if self._last_eth_book is not None:
            rows.append(self._last_eth_book.row)
        if self._last_binance_row is not None:
            rows.append(self._last_binance_row)
        for mk in macro_keys:
            mr = self._cached_macro_rows.get(mk)
            if mr is not None:
                rows.append(mr)
        if self._last_options is not None:
            rows.extend(self._last_options.rows[:3])
        self._last_rows = rows

        # Patience diff vs previous live tick
        cur_snap = self._snapshot_text()
        if self._prev_snapshot_text:
            self._last_diff = format_patdiff(
                self._prev_snapshot_text,
                cur_snap,
                old_label=f"tick #{self.tick_seq_var.value - 1}",
                new_label=f"tick #{self.tick_seq_var.value}",
            )
        else:
            self._last_diff = ""
        self._prev_snapshot_text = cur_snap

        last_cycle = self.tracer.cycles[-1] if self.tracer.cycles else None
        ok_count = sum(1 for s in self._last_statuses if s.ok)
        self.history.append(
            {
                "tick": self.tick_seq_var.value,
                "ts": self._last_poll_at,
                "btc": round(self.btc_spot.value, 2),
                "eth": round(self.eth_spot.value, 2),
                "iv_pct": round(self.btc_iv_pct.value, 2),
                "spread_bps": round(self.spread_bps_var.value, 4),
                "imbalance": round(self.obs_imbalance.value(), 4),
                "map_evals": self.last_tick_map_evals,
                "total_levels": self._last_total_levels,
                "recomputed": last_cycle.num_recomputed if last_cycle else 0,
                "cutoff": last_cycle.num_cutoff if last_cycle else 0,
            }
        )
        self.history = self.history[-30:]

        self.last_note = (
            f"Live tick #{self.tick_seq_var.value}: {ok_count}/{len(self._last_statuses)} "
            f"providers OK ({self._last_poll_ms:.0f} ms) — IncrMap evaluated "
            f"{self.last_tick_map_evals}/{self._last_total_levels} levels."
        )
        self.last_note_key = "note.live.polled"
        self.last_note_params = {
            "tick": self.tick_seq_var.value,
            "ok": ok_count,
            "total": len(self._last_statuses),
            "ms": f"{self._last_poll_ms:.0f}",
            "evals": self.last_tick_map_evals,
            "levels": self._last_total_levels,
        }
        return self.to_dict()

    def to_dict(self) -> dict[str, Any]:
        active_book = (
            self._last_btc_book if self.instrument == "BTC-PERPETUAL" else self._last_eth_book
        )
        bids_sorted = sorted(self.bids_map.data.items(), key=lambda kv: -kv[0])
        asks_sorted = sorted(self.asks_map.data.items(), key=lambda kv: kv[0])
        ecb_usd = self._cached_macro_rows.get("ecb_usd")
        ecb_krw = self._cached_macro_rows.get("ecb_krw")
        ecb_jpy = self._cached_macro_rows.get("ecb_jpy")
        ecb_y10 = self._cached_macro_rows.get("ecb_yield")
        nyfed = self._cached_macro_rows.get("nyfed")
        boc = self._cached_macro_rows.get("boc")

        usd_jpy: float | None = None
        if ecb_usd and ecb_usd.value and ecb_jpy and ecb_jpy.value:
            u = float(ecb_usd.value)
            if u > 0:
                usd_jpy = round(float(ecb_jpy.value) / u, 2)

        last_cycle = self.tracer.cycles[-1] if self.tracer.cycles else None
        btc_g = self.obs_btc_call.value() if self.tick_seq_var.value > 0 else None
        eth_g = self.obs_eth_put.value() if self.tick_seq_var.value > 0 else None

        return {
            "initialized": self.tick_seq_var.value > 0,
            "tick": self.tick_seq_var.value,
            "instrument": self.instrument,
            "cutoff_usd": self.cutoff_usd,
            "fetched_at": self._last_poll_at,
            "poll_ms": round(self._last_poll_ms, 1),
            "market": {
                "btc_mark": round(self.btc_spot.value, 2) if self._last_btc_book else None,
                "btc_index": round(self._last_btc_book.index_price, 2)
                if self._last_btc_book
                else None,
                "eth_mark": round(self.eth_spot.value, 2) if self._last_eth_book else None,
                "eth_index": round(self._last_eth_book.index_price, 2)
                if self._last_eth_book
                else None,
                "btc_atm_iv_pct": self._last_options.atm_iv_pct if self._last_options else None,
                "active_option_contracts": self._last_options.active_contracts
                if self._last_options
                else 0,
                "best_bid": active_book.best_bid if active_book else None,
                "best_ask": active_book.best_ask if active_book else None,
                "spread_usd": round(active_book.best_ask - active_book.best_bid, 4)
                if active_book
                else None,
                "spread_bps": round(self.spread_bps_var.value, 4) if active_book else None,
                "funding_8h": active_book.funding_8h if active_book else None,
                "open_interest": active_book.open_interest if active_book else None,
                "binance_btc": float(self._last_binance_row.value)
                if self._last_binance_row and self._last_binance_row.value is not None
                else None,
            },
            "macro": {
                "nyfed_effr_pct": float(nyfed.value) if nyfed and nyfed.value else None,
                "nyfed_date": nyfed.period if nyfed else None,
                "usd_krw": round(self.usd_krw.value, 2) if (ecb_usd and ecb_krw) else None,
                "usd_jpy": usd_jpy,
                "eur_usd": float(ecb_usd.value) if ecb_usd and ecb_usd.value else None,
                "ecb_fx_date": ecb_usd.period if ecb_usd else None,
                "ecb_10y_pct": float(ecb_y10.value) if ecb_y10 and ecb_y10.value else None,
                "ecb_10y_date": ecb_y10.period if ecb_y10 else None,
                "boc_usdcad": float(boc.value) if boc and boc.value else None,
                "boc_date": boc.period if boc else None,
            },
            "incremental": {
                "stabilizations": self.state.stabilization_num,
                "necessary_nodes": len(self.state.necessary_nodes()),
                "last_recomputed": last_cycle.num_recomputed if last_cycle else 0,
                "last_cutoff": last_cycle.num_cutoff if last_cycle else 0,
                "total_cutoff": self.state.stats.num_nodes_cutoff,
                "invariants_ok": True,
                "regime": self.obs_regime.value() if self.tick_seq_var.value > 0 else "NORMAL",
                "effective_vol_pct": round(self.obs_vol.value() * 100.0, 2)
                if self.tick_seq_var.value > 0
                else None,
                "portfolio_pv_usd": (
                    self.obs_pv_usd.value() if self.tick_seq_var.value > 0 else None
                ),
                "portfolio_pv_krw": (
                    self.obs_pv_krw.value() if self.tick_seq_var.value > 0 else None
                ),
                "net_delta_usd": (
                    self.obs_delta_usd.value() if self.tick_seq_var.value > 0 else None
                ),
                "btc_strike": self.btc_strike.value,
                "eth_strike": self.eth_strike.value,
                "btc_call": {
                    "price": round(btc_g.price, 2),
                    "delta": round(btc_g.delta, 4),
                    "gamma": round(btc_g.gamma, 6),
                    "vega": round(btc_g.vega, 2),
                    "position_value": round(btc_g.position_value, 2),
                }
                if btc_g
                else None,
                "eth_put": {
                    "price": round(eth_g.price, 2),
                    "delta": round(eth_g.delta, 4),
                    "gamma": round(eth_g.gamma, 6),
                    "vega": round(eth_g.vega, 2),
                    "position_value": round(eth_g.position_value, 2),
                }
                if eth_g
                else None,
                "bid_depth_usd": round(self.obs_bid_depth.value(), 2)
                if self.tick_seq_var.value > 0
                else 0.0,
                "ask_depth_usd": round(self.obs_ask_depth.value(), 2)
                if self.tick_seq_var.value > 0
                else 0.0,
                "imbalance": round(self.obs_imbalance.value(), 4)
                if self.tick_seq_var.value > 0
                else 0.0,
                "last_tick_map_evals": self.last_tick_map_evals,
                "total_map_evals": self.map_evals,
                "changed_levels": self._last_changed_levels,
                "total_levels": self._last_total_levels,
            },
            "orderbook": {
                "bids": [{"price": px, "qty": q} for px, q in bids_sorted],
                "asks": [{"price": px, "qty": q} for px, q in asks_sorted],
            },
            "top_options": list(self._last_options.top_contracts) if self._last_options else [],
            "alerts": [
                {
                    "name": obs.value().name,
                    "severity": obs.value().severity,
                    "status": obs.value().status.value,
                    "consecutive": obs.value().consecutive_matches,
                    "for_cycles": obs.value().for_cycles,
                    "transitions": obs.value().transitions,
                    "expr": obs.value().rendered_expr,
                }
                for obs in self.obs_alerts
            ]
            if self.tick_seq_var.value > 0
            else [],
            "meta_alerts": [
                {
                    "rule_name": m.rule_name,
                    "kind": m.kind,
                    "detail": m.detail,
                    "transitions": m.transitions,
                }
                for m in self.obs_meta.value()
            ]
            if self.tick_seq_var.value > 0
            else [],
            "providers": [s.to_dict() for s in self._last_statuses],
            "rows": [r.to_dict() for r in self._last_rows],
            "history": list(self.history),
            "patdiff": self._last_diff,
            "note": self.last_note,
            "note_key": self.last_note_key,
            "note_params": self.last_note_params,
        }


__all__ = [
    "DeribitBookSnapshot",
    "DeribitOptionsSnapshot",
    "FeedError",
    "FeedRow",
    "LiveGreeks",
    "LiveMarketFeedEngine",
    "ProviderStatus",
    "SharedMacroCache",
    "fetch_binance_futures_ticker",
    "fetch_boc_fx",
    "fetch_deribit_options_summary",
    "fetch_deribit_orderbook",
    "fetch_ecb_fx",
    "fetch_ecb_yield",
    "fetch_nyfed_effr",
    "http_get_bytes",
    "http_get_json",
]
