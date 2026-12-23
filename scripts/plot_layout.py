"""A shared, unit-preserving layout for Matplotlib and portable SVG."""
import math
from collections import defaultdict

INK, MID, GRID, BLUE = "#153344", "#46606D", "#DFE6EB", "#126C82"


def _scale(values, start, stop, baseline=False):
    lo, hi = min(values), max(values)
    if baseline:
        lo, hi = min(0.,lo), max(0.,hi)
    if lo==hi:
        pad = max(.5, abs(lo)*.05)
        lo,hi = lo-pad,hi+pad
    span = hi-lo
    if not math.isfinite(span) or span/5<=0:
        raise ValueError("坐标跨度不可表示，请调整字段量纲")
    power = 10**math.floor(math.log10(span/5))
    step = next(s*power for s in (1,2,2.5,5,10,20) if s*power>=span/5)
    lo = lo if baseline and lo==0 else lo-.07*span
    hi = hi if baseline and hi==0 else hi+.07*span
    ticks = [i*step for i in range(math.ceil(lo/step), math.floor(hi/step)+1)]
    return lambda x: start+(stop-start)*((x-lo)/(hi-lo)), ticks


def _fmt(x):
    return f"{x:.5g}" if x else "0"


class Canvas:
    def __init__(self, w, h):
        self.width, self.height = w, h
        self.items = []

    def text(self,x,y,s,size=15,anchor="center",color=INK,bold=False):
        self.items.append(("text", x,y,str(s),size,anchor,color,bold))

    def line(self,x,y,a,b,c=GRID,lw=1,dash=False):
        self.items.append(("line", x,y,a,b,c,lw,dash))

    def rect(self,x,y,w,h,c):
        self.items.append(("polygon", [(x,y),(x+w,y),(x+w,y+h),(x,y+h)], c))

    def dot(self,x,y,r=4,c=INK):
        self.items.append(("dot", x,y,r,c))

    def yaxis(self,values,left,right,label,baseline=False):
        h = self.height
        y, ticks = _scale(values,h-108,115,baseline)
        for v in ticks:
            self.line(left,y(v),right,y(v),MID if v==0 else GRID)
            self.text(left-13,y(v),_fmt(v),14,"right")
        self.text(left,89,label,15,"left",MID,True)
        return y

    def save(self, paths, out, family):
        import matplotlib as mpl
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
        from matplotlib.patches import Polygon
        with mpl.rc_context({"font.family":family, "svg.fonttype":"none", "svg.hashsalt":"science",
                             "text.parse_math":False}):
            fig = Figure(figsize=(self.width/96, self.height/96), dpi=192)
            FigureCanvasAgg(fig)
            ax = fig.add_axes((0,0,1,1), xlim=(0,self.width), ylim=(self.height,0))
            ax.axis("off")
            for op,*args in self.items:
                if op=="text":
                    x,y,s,size,anchor,col,bold = args
                    ax.text(x,y,s,fontsize=size*.75,ha=anchor,va="center",
                            weight="bold" if bold else "normal",color=col,zorder=10)
                elif op=="line":
                    x,y,a,b,c,lw,dash = args
                    ax.plot([x,a],[y,b],"--" if dash else "-",color=c,lw=lw*.75,zorder=3)
                elif op=="polygon":
                    pts,c = args
                    ax.add_patch(Polygon(pts,closed=True,color=c,lw=0,zorder=1))
                else:
                    x,y,r,c = args
                    ax.plot(x,y,"o",ms=1.5*r,mfc=c,mec="white",mew=.58,zorder=4)
            fig.savefig(out/paths["png"],dpi=192)
            fig.savefig(out/paths["svg"],metadata={"Date":None})


def _bars(g,rows,render):
    bars = g["groups"]
    w, h = max(790,150+len(bars)*176), 604
    c = Canvas(w,h)
    left,right = 126,w-36
    limits = [r["y"] for r in rows] + [v for b in bars for v in b["ci"] or ()]
    y = c.yaxis(limits,left,right,render(g["axes"]["y"]),True)
    step = (right-left)/len(bars)
    prev = None
    members = defaultdict(list)
    for row in rows:
        members[row["summary_id"]].append(row)
    for i,b in enumerate(bars):
        x = left+(i+.5)*step
        bw = min(124, .76*step)
        y0,y1 = y(0),y(b["mean"])
        c.rect(x-bw/2,min(y0,y1),bw,abs(y1-y0),"#B0D4D7")
        c.line(x-bw/2,y1,x+bw/2,y1,BLUE,2)
        for row in members[b["id"]]:
            c.dot(x+bw*row["offset"],y(row["y"]),3.8,"#275F76")
        if b["ci"] is not None:
            # Place the interval to one side so observations cannot hide it.
            xc = x+.385*bw
            a,z = map(y,b["ci"])
            c.line(xc,a,xc,z,INK,2)
            for v in (a,z):
                c.line(xc-7,v,xc+7,v,INK,2)
        levels = b["levels"]
        if i and levels[0]!=prev:
            c.line(x-step/2,115,x-step/2,h-105,"#B1C1C7",1,True)
        prev = levels[0]
        for j,v in enumerate(levels):
            c.text(x,h-88+19*j,render(str(v),12),14,bold=(j==0))
        c.text(x,h-47,("n="+str(b["n"]))+("  CI NA" if b["ci"] is None else ""),13,color=MID)
    c.text((left+right)/2,h-20," / ".join(render(g["axes"][k]) for k in ("group","hue") if k in g["axes"]),15)
    return c, "Group means", "Observed points and 95% t intervals"


def _paired(g,rows,render):
    c = Canvas(790,560)
    u = render(g["unit"]) if g["unit"] else "unit unspecified"
    y = c.yaxis([r[k] for r in rows for k in ("x","y")],126,745,"Value ("+u+")")
    for r in rows:
        up = r["y"] >= r["x"]
        c.line(214,y(r["x"]),648,y(r["y"]),BLUE if up else "#866043",1.45,not up)
        for x,k in ((214,"x"),(648,"y")):
            c.dot(x,y(r[k]),4)
    for x,k in ((214,"x"),(648,"y")):
        c.text(x,492,render(g["axes"][k],19),16,bold=True)
    c.text(416,531,"Dashed: decrease     /     Solid: increase or no change",15,color=MID)
    return c,"Paired measurements","One line per complete pair"


def _scatter(g,rows,render):
    c = Canvas(866,594)
    left,right = 124,826
    curve = g["curve"]
    band = curve[0]["ci"] is not None
    values = [r["y"] for r in rows]+[v for p in curve for v in (p["ci"] or [p["mean"]])]
    y = c.yaxis(values,left,right,render(g["axes"]["y"]))
    x,ticks = _scale([r["x"] for r in rows],left,right)
    if band:
        poly = ([(x(p["x"]),y(p["ci"][0])) for p in curve]+
                [(x(p["x"]),y(p["ci"][1])) for p in reversed(curve)])
        c.items.append(("polygon",poly,"#B7D7DC"))
    for r in rows:
        c.dot(x(r["x"]),y(r["y"]),4,BLUE)
    c.line(x(curve[0]["x"]),y(curve[0]["mean"]),x(curve[-1]["x"]),y(curve[-1]["mean"]),INK,2.8)
    c.line(left,486,right,486,MID)
    for v in ticks:
        c.text(x(v),510,_fmt(v),14)
    c.text((left+right)/2,552,render(g["axes"]["x"]),16)
    note = f"{100*g['confidence']:.4g}% pointwise CI for mean" if band else "CI unavailable"
    return c,"Linear fit", f"OLS    |    R2 = {g['r2']:.4g}    |    {note}"


def _matrix(g,rows,render):
    names = list(g["axes"])
    size = 90 if len(names)<=8 else 76
    n = len(names)
    side = n*size
    c = Canvas(side+485,max(410,side+192))
    for i,k in enumerate(names):
        pos = (i+.5)*size
        c.text(74+pos,107,k,15,bold=True)
        c.text(47,130+pos,k,15,bold=True)
        c.text(side+111,138+i*29,k,14,"left",BLUE,True)
        c.text(side+156,138+i*29,render(g["axes"][k],20),14,"left")
    for e in g["cells"]:
        r = e["r"]
        if r is None:
            fill, fg = "#E9EBED",INK
        else:
            end = (16,76,104) if r>=0 else (145,59,25)
            fill = "#" + "".join(f"{round(248+(v-248)*abs(r)):02x}" for v in end)
            fg = "white" if abs(r)>.70 else "#10202A"
        i,j = names.index(e["row"]), names.index(e["col"])
        for row,col in sorted({(i,j),(j,i)}):
            x,y = 74+col*size,130+row*size
            c.rect(x+1,y+1,size-2,size-2,fill)
            text = "NA" if r is None else ("0.00" if abs(r)<.005 else f"{r:+.2f}")
            c.text(x+size/2,y+size/2-10,text,16,color=fg,bold=True)
            c.text(x+size/2,y+size/2+13,f"n={e['n']}",13,color=fg)
    c.text(74,c.height-30,"-1 to +1    /    Darker cells indicate larger |r|    /    NA = undefined",14,"left",MID)
    return c,g["coefficient"].capitalize()+" correlations","Pairwise complete observations"


def _forest(g,rows,render):
    log = g["effect"]=="odds_ratio"
    est = g["estimates"]
    c = Canvas(1330,244+76*len(est))
    x0,x1 = 418,912
    null = 1 if log else 0
    transform = math.log10 if log else float
    vals = [transform(v) for e in est for v in [e["estimate"],*e["ci"]]
            if v is not None and (v>0 or not log)]
    x,ticks = _scale(vals+[transform(null)],x0,x1)
    base = x(transform(null))
    c.line(base,112,base,c.height-94,MID,1.8,True)
    c.text(32,91,"Contrast and event",15,"left",MID,True)
    c.text(959,91,"Estimate [confidence interval]",15,"left",MID,True)
    for i,e in enumerate(est):
        y = 148+i*76
        low,high = e["ci"]
        center = e["estimate"]
        c.line(32,y-38,1290,y-38)
        c.text(32,y-9,render(e["label"],31),15,"left",INK,True)
        c.text(32,y+14,f"{e['id']}    n={e['n']}",14,"left",MID)
        a = x0 if log and low==0 else x(transform(low))
        b = x1 if high is None else x(transform(high))
        c.line(a,y,b,y,BLUE,2.5)
        for pos,direction in [(a,1),(b,-1)]:
            if pos in (x0,x1):
                for sign in (1,-1):
                    c.line(pos,y,pos+9*direction,y+sign*7,BLUE,2.5)
            else:
                c.line(pos,y-6,pos,y+6,BLUE,2)
        if center is not None and (not log or center>0):
            c.dot(x(transform(center)),y,6)
        fmt = lambda v: "+inf" if v is None else _fmt(v)
        c.text(959,y-9,f"{fmt(center)} [{fmt(low)}, {fmt(high)}]",16,"left",INK,True)
        c.text(959,y+14,f"{100*e['confidence']:.4g}%  {e['ci_method']}",14,"left",MID)
    c.line(x0,c.height-94,x1,c.height-94,MID)
    for v in ticks:
        c.text(x(v),c.height-69,_fmt(10**v if log else v),13)
    c.text((x0+x1)/2,c.height-31,"Odds ratio (log scale)" if log else "Risk difference (proportion)",16)
    return c,"Binary outcomes","Reference = "+str(null)+"    |    n counts unique rows"


def build(g,rows,render):
    fn = {"grouped_bar":_bars,"paired_slope":_paired,"scatter_fit":_scatter,
          "heatmap":_matrix,"forest":_forest}[g["spec"]["type"]]
    selected = [r for r in rows if r["included"]]
    c,heading,note = fn(g,selected,render)
    title = g["spec"].get("title")
    c.text(32,26,render(title,38) if title else heading,22,"left",INK,True)
    c.text(32,57,f"n = {len(selected)}    |    {len(rows)-len(selected)} excluded    |    {note}",15,"left",MID)
    return c
