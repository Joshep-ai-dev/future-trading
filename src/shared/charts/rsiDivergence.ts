/**
 * RSI divergence, matching TradingView's built-in RSI "Calculate Divergence":
 * pivots are found on the RSI with `left`/`right` lookback bars, and each new pivot
 * is compared with the previous pivot of the same type when the bars between them
 * fall within [rangeMin, rangeMax].
 *
 * - Regular bullish: price lower low, RSI higher low.   Hidden bullish: price higher low, RSI lower low.
 * - Regular bearish: price higher high, RSI lower high. Hidden bearish: price lower high, RSI higher high.
 *
 * A pivot is only known `right` bars later, so a divergence is confirmed at
 * `confirmedAt` (pivot bar + right) and never changes after that (no repainting).
 */
export type DivergenceSettings={left:number;right:number;rangeMin:number;rangeMax:number;hidden:boolean};
export type DivergencePoint={time:number;osc:number;price:number};
export type Divergence={kind:'bull'|'bear';hidden:boolean;from:DivergencePoint;to:DivergencePoint;confirmedAt:number};
type Bar={time:number;high:number;low:number};

function isPivot(osc:(number|null)[],index:number,left:number,right:number,low:boolean){
  const value=osc[index];
  if(value===null)return false;
  for(let k=index-left;k<=index+right;k++){
    if(k===index)continue;
    const other=osc[k];
    if(other===null||other===undefined)return false;
    // Strict on the left, inclusive on the right: a flat run counts once, at its first bar.
    if(low?(k<index?other<=value:other<value):(k<index?other>=value:other>value))return false;
  }
  return true;
}

export function rsiDivergences(bars:readonly Bar[],osc:readonly (number|null)[],settings:DivergenceSettings):Divergence[]{
  const {left,right,rangeMin,rangeMax,hidden}=settings;
  const values=[...osc];
  const result:Divergence[]=[];
  let previousLow:number|null=null,previousHigh:number|null=null;
  const inRange=(index:number,previous:number)=>{const between=index-previous-1;return between>=rangeMin&&between<=rangeMax;};
  const point=(index:number,price:number):DivergencePoint=>({time:bars[index].time,osc:values[index]!,price});
  for(let index=left;index+right<bars.length;index++){
    if(isPivot(values,index,left,right,true)){
      if(previousLow!==null&&inRange(index,previousLow)){
        const oscNow=values[index]!,oscBefore=values[previousLow]!,priceNow=bars[index].low,priceBefore=bars[previousLow].low;
        const regular=priceNow<priceBefore&&oscNow>oscBefore;
        const concealed=hidden&&priceNow>priceBefore&&oscNow<oscBefore;
        if(regular||concealed)result.push({kind:'bull',hidden:!regular,from:point(previousLow,priceBefore),to:point(index,priceNow),confirmedAt:bars[index+right].time});
      }
      previousLow=index;
    }
    if(isPivot(values,index,left,right,false)){
      if(previousHigh!==null&&inRange(index,previousHigh)){
        const oscNow=values[index]!,oscBefore=values[previousHigh]!,priceNow=bars[index].high,priceBefore=bars[previousHigh].high;
        const regular=priceNow>priceBefore&&oscNow<oscBefore;
        const concealed=hidden&&priceNow<priceBefore&&oscNow>oscBefore;
        if(regular||concealed)result.push({kind:'bear',hidden:!regular,from:point(previousHigh,priceBefore),to:point(index,priceNow),confirmedAt:bars[index+right].time});
      }
      previousHigh=index;
    }
  }
  return result;
}
