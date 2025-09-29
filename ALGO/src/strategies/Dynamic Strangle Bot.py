import logging
from datetime import datetime
import pandas as pd
import talib
import csv

from instruments.Instruments import Instruments
from models.Direction import Direction
from models.ProductType import ProductType
from strategies.BaseStrategy import BaseStrategy
from utils.Utils import Utils
from trademgmt.Trade import Trade
from trademgmt.TradeManager import TradeManager

class DynamicStrangleBNF(BaseStrategy):
    __instance = None

    @staticmethod
    def getInstance():
        if DynamicStrangleBNF.__instance is None:
            DynamicStrangleBNF()
        return DynamicStrangleBNF.__instance

    def __init__(self):
        if DynamicStrangleBNF.__instance is not None:
            raise Exception("This class is a singleton!")
        super().__init__("DynamicStrangleBNF")
        DynamicStrangleBNF.__instance = self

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

        futureSymbol = Utils.prepareMonthlyExpiryFuturesSymbol("BANKNIFTY")
        quote = self.getQuote(futureSymbol)
        if quote is None:
            logging.error("%s: Could not get quote for %s", self.getName(), futureSymbol)
            return

        price = quote.lastTradedPrice
        if self.entryPrice is None:
            if self.shouldEnterTrade():
                self.entryPrice = price
                self.adjustStrikes(price)
        elif now <= self.stopTimestamp:
            if self.shouldAdjust(price):
                TradeManager.exitAllTrades(self.getName())
                self.adjustStrikes(price)

    def shouldEnterTrade(self):
        futureSymbol = Utils.prepareMonthlyExpiryFuturesSymbol("BANKNIFTY")
        candles = self.getHistoricalData(futureSymbol, interval="5minute", lookback=100)
        if candles is None or len(candles) < 20:
            logging.warning("%s: Not enough candle data to calculate indicators.", self.getName())
            return False

        df = pd.DataFrame(candles)
        df["rsi"] = talib.RSI(df["close"], timeperiod=14)
        df["adx"] = talib.ADX(df["high"], df["low"], df["close"], timeperiod=14)
        df["+di"] = talib.PLUS_DI(df["high"], df["low"], df["close"], timeperiod=14)
        df["-di"] = talib.MINUS_DI(df["high"], df["low"], df["close"], timeperiod=14)

        latest = df.iloc[-1]
        cond1 = 40 < latest["rsi"] < 60
        cond2 = latest["adx"] < 25
        cond3 = latest["adx"] < latest["+di"]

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
        peSymbol = Utils.prepareWeeklyOptionsSymbol("BANKNIFTY", peStrike, "PE")
        ceSymbol = Utils.prepareWeeklyOptionsSymbol("BANKNIFTY", ceStrike, "CE")

        self.placeTrade(peSymbol, numLots)
        self.placeTrade(ceSymbol, numLots)
        logging.info("%s: Adjusted to PE %s and CE %s", self.getName(), peSymbol, ceSymbol)

    def getAdjustedStrikes(self, entryPrice, currentPrice):
        # Find how many 50-point steps the price has moved from entry
        steps = int(round((currentPrice - entryPrice) / 50.0))

        # Base strikes: 100 points away on each side from entry price
        basePE = entryPrice - 100
        baseCE = entryPrice + 100

        # Adjustments move the strike on the side of movement by 100, keeping the other fixed
        if steps > 0:  # market moved up
            peStrike = basePE + (steps - 1) * 0 * 50  # stays same until CE shifts
            ceStrike = baseCE + steps * 50
        elif steps < 0:  # market moved down
            peStrike = basePE + abs(steps) * -50
            ceStrike = baseCE + (abs(steps) - 1) * 0 * 50
        else:
            peStrike = basePE
            ceStrike = baseCE

        # Round to nearest 50
        peStrike = Utils.getNearestStrikePrice(peStrike, 50)
        ceStrike = Utils.getNearestStrikePrice(ceStrike, 50)

        return peStrike, ceStrike

    def placeTrade(self, symbol, numLots):
        quote = self.getQuote(symbol)
        if quote is None:
            logging.error("%s: Quote not found for %s", self.getName(), symbol)
            return

        if self.isPaperTrade:
            self.paperTrades.append({
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "symbol": symbol,
                "price": quote.lastTradedPrice,
                "qty": numLots * Instruments.getInstrumentDataBySymbol(symbol)['lot_size']
            })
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
            trade.qty = isd['lot_size'] * numLots

            trade.target = 0
            trade.intradaySquareOffTimestamp = Utils.getEpoch(self.squareOffTimestamp)

            TradeManager.addNewTrade(trade)

    def exportPaperTrades(self):
        if self.paperTrades:
            filename = f"paper_trades_{datetime.now().strftime('%Y%m%d')}.csv"
            with open(filename, mode='w', newline='') as file:
                writer = csv.DictWriter(file, fieldnames=["timestamp", "symbol", "price", "qty"])
                writer.writeheader()
                for trade in self.paperTrades:
                    writer.writerow(trade)
            logging.info("%s: Exported paper trades to %s", self.getName(), filename)
