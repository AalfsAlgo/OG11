import logging
from datetime import datetime
import pandas as pd, talib
#import talib
import csv
from core.Quotes import Quotes

from instruments.Instruments import Instruments
from models.Direction import Direction
from models.ProductType import ProductType
from strategies.BaseStrategy import BaseStrategy
from utils.Utils import Utils
from trademgmt.Trade import Trade
from trademgmt.TradeManager import TradeManager
import os
import json


class DynamicStrangleNIFTY(BaseStrategy):
    __instance = None

    @staticmethod
    def getInstance():
        if DynamicStrangleNIFTY.__instance is None:
            DynamicStrangleNIFTY()
        return DynamicStrangleNIFTY.__instance

    def __init__(self):
        if DynamicStrangleNIFTY.__instance is not None:
            raise Exception("This class is a singleton!")
        super().__init__("DynamicStrangleNIFTY")
        DynamicStrangleNIFTY.__instance = self

        self.productType = ProductType.MIS
        self.startTimestamp = Utils.getTimeOfToDay(9, 15, 0)
        self.stopTimestamp = Utils.getTimeOfToDay(14, 45, 0)
        self.squareOffTimestamp = Utils.getTimeOfToDay(15, 0, 0)
        self.maxTradesPerDay = None
        self.entryPrice = None
        self.peCurrent = None
        self.ceCurrent = None
        self.isPaperTrade = True
        self.paperTrades = []

    def canTradeToday(self):
        return True

    def process(self):
        now = datetime.now()
        if now < self.startTimestamp or now > self.squareOffTimestamp:
            return

        if now >= self.squareOffTimestamp:
            TradeManager.exitAllTrades(self.getName())
            self.exportPaperTrades()
            logging.info("[%s] Square off time reached. All trades exited.", self.getName())
            return

        # Use NIFTY spot index instead of futures
        spotSymbol = "NIFTY 50"
        quote = self.getQuote(spotSymbol)
        print(quote)
        if quote is None:
            logging.error("%s: Could not get quote for %s", self.getName(), spotSymbol)
            return

        price = Utils.getNearestStrikePrice(quote.lastTradedPrice, 50)  # round to nearest 50
        if self.entryPrice is None:
            if self.shouldEnterTrade():
                self.entryPrice = price
                self.adjustStrikes(price)
        elif now <= self.stopTimestamp:
            if self.shouldAdjust(price):
                TradeManager.exitAllTrades(self.getName())
                self.adjustStrikes(price)

    def shouldEnterTrade(self):
        spotSymbol = "NIFTY 50"
        instrument_token = Utils.getInstrumentTokenFromDump(spotSymbol, exchange="NSE")
        if not instrument_token:
            logging.error("%s: Instrument token not found for %s", self.getName(), spotSymbol)
            return False

        candles = Quotes.getHistoricalData(
            inputSymbol=spotSymbol,
            interval="5minute",
            days=3,   # fetch last 3 days of 5-min candles
            token=instrument_token,
            isFnO=False
            )

        if candles is None or len(candles) < 20:
            logging.warning("%s: Not enough candle data to calculate indicators.", self.getName())
            return False

        df = pd.DataFrame(candles)
        df["rsi"] = talib.RSI(df["close"], timeperiod=14)
        df["adx"] = talib.ADX(df["high"], df["low"], df["close"], timeperiod=14)
        df["+di"] = talib.PLUS_DI(df["high"], df["low"], df["close"], timeperiod=14)
        df["-di"] = talib.MINUS_DI(df["high"], df["low"], df["close"], timeperiod=14)

        latest = df.iloc[-1]
        #cond1 = 40 < latest["rsi"] < 60
        #cond2 = latest["adx"] < 25
        #cond3 = latest["adx"] < latest["+di"]
         # Relaxed conditions for testing
        cond1 = 30 < latest["rsi"] < 70   # widened RSI range
        cond2 = latest["adx"] < 50        # slightly higher threshold
        cond3 = latest["+di"] > latest["-di"]  # simplified trend condition


        if cond1 and cond2 and cond3:
            logging.info("%s: Entry condition passed with RSI %.2f, ADX %.2f", self.getName(), latest["rsi"], latest["adx"])
            return True
        else:
            logging.info("%s: Entry condition failed. RSI: %.2f, ADX: %.2f, +DI: %.2f", self.getName(), latest["rsi"], latest["adx"], latest["+di"])
            return False

    def shouldAdjust(self, currentPrice):
        expectedPE, expectedCE = self.getAdjustedStrikes(self.entryPrice, currentPrice)
        return expectedPE != self.peCurrent or expectedCE != self.ceCurrent

    def adjustStrikes(self, currentPrice):
        peStrike, ceStrike = self.getAdjustedStrikes(self.entryPrice, currentPrice)
        self.peCurrent = peStrike
        self.ceCurrent = ceStrike

        numLots = self.calculateLotsPerTrade()
        peSymbol = Utils.prepareWeeklyOptionsSymbol("NIFTY", peStrike, "PE")
        ceSymbol = Utils.prepareWeeklyOptionsSymbol("NIFTY", ceStrike, "CE")

        self.placeTrade(peSymbol, numLots)
        self.placeTrade(ceSymbol, numLots)
        logging.info("%s: Adjusted to PE %s and CE %s", self.getName(), peSymbol, ceSymbol)

    def getAdjustedStrikes(self, entryPrice, currentPrice):
        """
        Alternates between 200 and 300 gap strangles as the market
        moves in 50-point steps from the entry price.
        """
        # step = how many 50-pt moves from entry
        steps = int(round((currentPrice - entryPrice) / 50.0))

        # Base strikes for step 0 (small strangle, 200 gap)
        peStrike = entryPrice - 100
        ceStrike = entryPrice + 100

        # Walk through steps
        for i in range(1, abs(steps) + 1):
            if steps > 0:  # Market UP, adjust CE side
                if i % 2 == 1:  # odd step = big strangle
                    ceStrike += 100
                else:           # even step = small strangle
                    peStrike += 100

            else:  # Market DOWN, adjust PE side
                if i % 2 == 1:  # odd step = big strangle
                    peStrike -= 100
                else:           # even step = small strangle
                    ceStrike -= 100

        # Round strikes to nearest 50 (safety)
        peStrike = Utils.getNearestStrikePrice(peStrike, 50)
        ceStrike = Utils.getNearestStrikePrice(ceStrike, 50)

        return peStrike, ceStrike

    # === NEW PnL CALCULATOR ===
    def calculatePnL(self, trades):
        pnl = 0.0
        for trade in trades:
            symbol = trade["symbol"]
            side = trade["side"]
            entry_price = trade["price"]
            qty = trade["qty"]

            ltp = Utils.getLastTradedPrice(symbol)
            if ltp is None:   # ⚠️ Skip if no price yet
                logging.warning(f"PnL calc skipped: No LTP found for {symbol}")
                continue
            if side == "SELL":
                pnl += (entry_price - ltp) * qty
            else:
                pnl += (ltp - entry_price) * qty
        return pnl
            
    def placeTrade(self, symbol, numLots, isBuy=False):
        quote = self.getQuote(symbol)
        if quote is None:
            logging.error("%s: Quote not found for %s", self.getName(), symbol)
            return

        if self.isPaperTrade:
            trade = {
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "symbol": symbol,
                "side": "BUY" if isBuy else "SELL",
                "price": quote.lastTradedPrice,
                "qty": numLots * Instruments.getInstrumentDataBySymbol(symbol)["lot_size"]
            }
            self.paperTrades.append(trade)

            # Calculate running PnL
            running_pnl = self.calculatePnL(self.paperTrades)
            trade["running_pnl"] = running_pnl

            logging.info("PAPER TRADE: %s | Running P&L: %.2f", trade, running_pnl)

            # Write to CSV instantly
            date_str = datetime.now().strftime("%Y%m%d")
            filename = f"paper_trades_{date_str}.csv"
            file_exists = os.path.isfile(filename)
            with open(filename, mode="a", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=["timestamp", "symbol", "side", "price", "qty", "running_pnl"])
                if not file_exists:
                    writer.writeheader()
                writer.writerow(trade)

        else:
            trade = Trade(symbol)
            trade.strategy = self.getName()
            trade.isOptions = True
            trade.direction = Direction.SHORT
            trade.productType = self.productType
            trade.placeMarketOrder = True
            trade.requestedEntry = quote.lastTradedPrice
            trade.timestamp = Utils.getEpoch(datetime.now())

            isd = Instruments.getInstrumentDataBySymbol(symbol)
            trade.qty = isd["lot_size"] * numLots

            trade.target = 0
            trade.intradaySquareOffTimestamp = Utils.getEpoch(self.squareOffTimestamp)

            TradeManager.addNewTrade(trade)

    def exportPaperTrades(self):
        if self.paperTrades:
            filename = f"paper_trades_{datetime.now().strftime('%Y%m%d')}.csv"
            with open(filename, mode='w', newline='') as file:
                writer = csv.DictWriter(file, fieldnames=["timestamp", "symbol", "side", "price", "qty", "running_pnl"])
                writer.writeheader()
                for trade in self.paperTrades:
                    writer.writerow(trade)
            logging.info("%s: Exported paper trades to %s", self.getName(), filename)