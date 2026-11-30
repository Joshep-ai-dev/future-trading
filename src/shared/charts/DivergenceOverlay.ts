import type {IPrimitivePaneRenderer,ISeriesPrimitive,SeriesAttachedParameter,Time,UTCTimestamp} from 'lightweight-charts';

/** One divergence line with a TradingView-style label at its end (below for bullish, above for bearish). */
export type DivergenceLine={from:{time:number;value:number};to:{time:number;value:number};color:string;label:string;below:boolean;dashed:boolean};

/** Divergence lines and labels on an RSI pane or on the price series. */
export class DivergenceOverlay implements ISeriesPrimitive<Time>{
  private host:SeriesAttachedParameter<Time>|null=null;
  private lines:DivergenceLine[]=[];
  private visible=true;
  constructor(private lineWidth=2){}
  private renderer:IPrimitivePaneRenderer={draw:target=>target.useMediaCoordinateSpace(({context:ctx,mediaSize})=>{
    const host=this.host;
    if(!host||!this.visible||!this.lines.length)return;
    const scale=host.chart.timeScale();
    ctx.save();
    ctx.font='600 11px -apple-system, BlinkMacSystemFont, "Trebuchet MS", Roboto, sans-serif';
    ctx.textBaseline='middle';ctx.textAlign='center';
    for(const line of this.lines){
      const x1=scale.timeToCoordinate(line.from.time as UTCTimestamp),x2=scale.timeToCoordinate(line.to.time as UTCTimestamp);
      const y1=host.series.priceToCoordinate(line.from.value),y2=host.series.priceToCoordinate(line.to.value);
      if(x1===null||x2===null||y1===null||y2===null)continue;
      if(Math.max(x1,x2)<-60||Math.min(x1,x2)>mediaSize.width+60)continue;
      ctx.strokeStyle=line.color;ctx.lineWidth=this.lineWidth;ctx.setLineDash(line.dashed?[5,4]:[]);
      ctx.beginPath();ctx.moveTo(x1,y1);ctx.lineTo(x2,y2);ctx.stroke();
      ctx.setLineDash([]);
      // Label box with a small pointer toward the pivot.
      const width=ctx.measureText(line.label).width+12,height=17,gap=6,arrow=5;
      const top=line.below?y2+gap+arrow:y2-gap-arrow-height;
      const left=x2-width/2;
      ctx.fillStyle=line.color;
      ctx.beginPath();
      if(line.below){ctx.moveTo(x2,y2+gap);ctx.lineTo(x2-arrow,top);ctx.lineTo(x2+arrow,top);}
      else{ctx.moveTo(x2,y2-gap);ctx.lineTo(x2-arrow,top+height);ctx.lineTo(x2+arrow,top+height);}
      ctx.closePath();ctx.fill();
      ctx.beginPath();ctx.roundRect(left,top,width,height,3);ctx.fill();
      ctx.fillStyle='#ffffff';ctx.fillText(line.label,x2,top+height/2+.5);
    }
    ctx.restore();
  })};
  private view={renderer:()=>this.renderer};
  attached(host:SeriesAttachedParameter<Time>){this.host=host;}
  detached(){this.host=null;}
  paneViews(){return [this.view];}
  setLines(lines:DivergenceLine[]){this.lines=lines;this.host?.requestUpdate();}
  setVisible(visible:boolean){this.visible=visible;this.host?.requestUpdate();}
}
