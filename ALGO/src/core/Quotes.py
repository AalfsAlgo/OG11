import logging
import datetime
from datetime import datetime, timedelta

from core.Controller import Controller
from models.Quote import Quote

class Quotes:
  @staticmethod
  def getQuote(tradingSymbol, isFnO = False):
    broker = Controller.getBrokerName()
    brokerLogin = Controller.getBrokerLogin()
    brokerHandle = brokerLogin.getBrokerHandle() if brokerLogin else None
    quote = None

    if broker == "zerodha" and brokerHandle:
      key = ('NFO:' + tradingSymbol) if isFnO else ('NSE:' + tradingSymbol)
      bQuoteResp = brokerHandle.quote(key)
      bQuote = bQuoteResp.get(key, {}) if bQuoteResp else {}

      # Debugging: log the keys actually returned by broker
      logging.debug(f"Broker quote keys for {tradingSymbol}: {list(bQuote.keys())}")

      # convert broker quote to our system quote
      quote = Quote(tradingSymbol)
      quote.tradingSymbol = tradingSymbol
      quote.lastTradedPrice = bQuote.get('last_price', 0)
      quote.lastTradedQuantity = bQuote.get('last_quantity', 0)
      quote.avgTradedPrice = bQuote.get('average_price', 0)
      quote.volume = bQuote.get('volume', 0)
      quote.totalBuyQuantity = bQuote.get('buy_quantity', 0)
      quote.totalSellQuantity = bQuote.get('sell_quantity', 0)

      ohlc = bQuote.get('ohlc', {}) or {}
      quote.open = ohlc.get('open', 0)
      quote.high = ohlc.get('high', 0)
      quote.low = ohlc.get('low', 0)
      quote.close = ohlc.get('close', 0)

      quote.change = bQuote.get('net_change', 0)
      quote.oiDayHigh = bQuote.get('oi_day_high', 0)
      quote.oiDayLow = bQuote.get('oi_day_low', 0)
      quote.lowerCiruitLimit = bQuote.get('lower_circuit_limit', 0)
      quote.upperCircuitLimit = bQuote.get('upper_circuit_limit', 0)
    else:
      # Either unsupported broker or broker handle missing
      logging.warning(f"No valid broker handle found for {broker}")
      quote = None

    return quote

  @staticmethod
  def getCMP(tradingSymbol):
    quote = Quotes.getQuote(tradingSymbol)
    if quote:
      return quote.lastTradedPrice
    else:
      return 0

  @staticmethod
  def getHistoricalData(inputSymbol, interval="5minute", lookback=100, token=None, isFnO=False, days=None):
    try:
      brokerHandle = Controller.getBrokerLogin().getBrokerHandle()

      if not token:
        raise Exception(f"Instrument token is required for {inputSymbol}")

      end = datetime.now()

      # Default window
      if days:
        start = end - timedelta(days=days)
      else:
        start = end - timedelta(minutes=lookback * 5)

      candles = brokerHandle.historical_data(
        instrument_token=token,
        from_date=start,
        to_date=end,
        interval=interval
        )

      # 🔄 Auto-fallback: if not enough data, refetch 3 days
      if candles is None or len(candles) < 30:
        fallback_days = 3
        print(f"[Auto-Fallback] Not enough data ({len(candles) if candles else 0}), refetching {fallback_days} days...")
        start = end - timedelta(days=fallback_days)
        candles = brokerHandle.historical_data(
          instrument_token=token,
          from_date=start,
          to_date=end,
          interval=interval
          )

      return candles or []
    except Exception as e:
      print(f"Error fetching historical data for {inputSymbol}: {e}")
      return []
