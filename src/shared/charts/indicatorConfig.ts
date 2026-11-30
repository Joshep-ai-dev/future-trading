import {defaultBollinger,type BollingerConfig,type PriceSource} from './bollingerBands';
import type {MacdMa} from './macd';
import type {VwapAnchor} from './vwap';

/** Studies drawn in their own pane under the price chart. */
export type IndicatorKind='atr'|'adx'|'rsi'|'macd';
/** Studies drawn over the price series. */
export type OverlayKind='volume'|'zigzag'|'supertrend'|'bollinger'|'triplema'|'vwap';
/** Settings dialogs: chart indicators plus the strategy's Trend SMA line. */
export type SettingsKind=IndicatorKind|OverlayKind|'trendsma';

export type MaSmoothing='RMA'|'SMA'|'EMA'|'WMA';
export type MaType='SMA'|'EMA';

/**
 * Every study instance stores this whole flat object, so keys are prefixed per indicator.
 * Adding an indicator: add its fields here and in `defaultIndicators`, then describe them
 * in `INDICATOR_SCHEMAS` (indicatorSchema.ts) - the settings dialog, validation and reset follow.
 */
export type IndicatorConfig={
  // Zig Zag
  zigzagDeviation:number;zigzagColor:string;zigzagWidth:number;
  // Trend SMA (strategy line, 'ma' study)
  trendSmaLength:number;trendSmaColor:string;trendSmaWidth:number;
  // Bollinger Bands
  bbLength:number;bbMaType:BollingerConfig['maType'];bbSource:BollingerConfig['source'];bbMultiplier:number;bbOffset:number;
  bbBasisColor:string;bbUpperColor:string;bbLowerColor:string;bbWidth:number;
  // Supertrend
  supertrendLength:number;supertrendMultiplier:number;stUpColor:string;stDownColor:string;stWidth:number;
  // Triple MA
  maType:MaType;maFast:number;maMid:number;maSlow:number;maFastColor:string;maMidColor:string;maSlowColor:string;maWidth:number;
  // RSI
  rsiLength:number;rsiUpper:number;rsiLower:number;rsiColor:string;rsiWidth:number;
  // RSI divergence (TradingView "Calculate Divergence")
  rsiDivergence:boolean;rsiDivLeft:number;rsiDivRight:number;rsiDivRangeMin:number;rsiDivRangeMax:number;
  rsiDivHidden:boolean;rsiDivOnPrice:boolean;rsiBullColor:string;rsiBearColor:string;
  // ADX
  diLength:number;adxLength:number;showDi:boolean;showStatus:boolean;showAdxLevels:boolean;adxTrendLevel:number;adxStrongLevel:number;
  adxWeakColor:string;adxTrendColor:string;adxStrongColor:string;diPlusColor:string;diMinusColor:string;
  adxBullBgColor:string;adxBearBgColor:string;adxWidth:number;
  // ATR
  atrLength:number;atrSmoothing:MaSmoothing;atrThreshold:number;atrColor:string;atrWidth:number;
  // MACD
  macdFast:number;macdSlow:number;macdSignal:number;macdSource:PriceSource;macdOscillatorMa:MacdMa;macdSignalMa:MacdMa;
  macdColor:string;macdSignalColor:string;macdGrowAboveColor:string;macdFallAboveColor:string;
  macdGrowBelowColor:string;macdFallBelowColor:string;macdWidth:number;
  // Volume (bars colored by candle direction, drawn at 50 % opacity like TradingView)
  volumeShowMa:boolean;volumeMaLength:number;volumeUpColor:string;volumeDownColor:string;volumeMaColor:string;volumeMaWidth:number;
  // VWAP
  vwapAnchor:VwapAnchor;vwapSource:PriceSource;vwapShowBands:boolean;vwapBandMultiplier:number;
  vwapColor:string;vwapBandColor:string;vwapWidth:number;
};

/** TradingView built-in defaults (inputs and plot colors). */
export const defaultIndicators:Readonly<IndicatorConfig>={
  zigzagDeviation:5,zigzagColor:'#2962ff',zigzagWidth:2,
  trendSmaLength:30,trendSmaColor:'#ff9800',trendSmaWidth:1,
  bbLength:defaultBollinger.length,bbMaType:defaultBollinger.maType,bbSource:defaultBollinger.source,
  bbMultiplier:defaultBollinger.multiplier,bbOffset:defaultBollinger.offset,
  bbBasisColor:'#2962ff',bbUpperColor:'#f23645',bbLowerColor:'#089981',bbWidth:1,
  supertrendLength:10,supertrendMultiplier:3,stUpColor:'#4caf50',stDownColor:'#f23645',stWidth:1,
  maType:'SMA',maFast:20,maMid:50,maSlow:100,maFastColor:'#00ff00',maMidColor:'#ff0000',maSlowColor:'#ffff00',maWidth:2,
  rsiLength:14,rsiUpper:70,rsiLower:30,rsiColor:'#7e57c2',rsiWidth:1,
  rsiDivergence:false,rsiDivLeft:5,rsiDivRight:5,rsiDivRangeMin:5,rsiDivRangeMax:60,
  rsiDivHidden:false,rsiDivOnPrice:true,rsiBullColor:'#4caf50',rsiBearColor:'#f23645',
  diLength:14,adxLength:14,showDi:false,showStatus:true,showAdxLevels:true,adxTrendLevel:25,adxStrongLevel:50,
  adxWeakColor:'#787b86',adxTrendColor:'#ff9800',adxStrongColor:'#4caf50',diPlusColor:'#00e676',diMinusColor:'#f23645',
  adxBullBgColor:'#4caf50',adxBearBgColor:'#f23645',adxWidth:2,
  atrLength:14,atrSmoothing:'RMA',atrThreshold:0.03,atrColor:'#b71c1c',atrWidth:1,
  macdFast:12,macdSlow:26,macdSignal:9,macdSource:'close',macdOscillatorMa:'EMA',macdSignalMa:'EMA',
  macdColor:'#2962ff',macdSignalColor:'#ff6d00',macdGrowAboveColor:'#26a69a',macdFallAboveColor:'#b2dfdb',
  macdGrowBelowColor:'#ffcdd2',macdFallBelowColor:'#ff5252',macdWidth:1,
  volumeShowMa:false,volumeMaLength:20,volumeUpColor:'#089981',volumeDownColor:'#f23645',volumeMaColor:'#2962ff',volumeMaWidth:1,
  vwapAnchor:'Session',vwapSource:'hlc3',vwapShowBands:true,vwapBandMultiplier:1,
  vwapColor:'#2962ff',vwapBandColor:'#4caf50',vwapWidth:1,
};
