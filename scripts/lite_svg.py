"""A dependency-free SVG preview drawn from charts.py's actual plotted quantities."""
import math
from html import escape


def draw(path,groups,geom,n,excluded):
    spec,labels = geom["spec"],geom["axes"]
    kind = spec["type"]
    horizontal = kind in ("bar","mean","box")
    width = 1190 if kind in ("scatter","line") else 960
    height = max(560,174+len(groups)*(48 if horizontal else 32))
    x0,x1,y0,y1 = (300 if horizontal else 130),890,115,height-90
    aliases = {}
    geom.update(backend="stdlib-svg",font="sans-serif",label_key=aliases)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
             f'width="{width}" height="{height}" font-family="sans-serif" fill="#18384c">',
             '<rect width="100%" height="100%" fill="white"/>']

    def label(value,limit):
        s = str(value)
        if all(32<=ord(c)<=126 for c in s) and 0 < len(s) <= limit:
            return s
        key = f"[L{len(aliases)+1}]"
        aliases[key] = s
        return key

    def text(x,y,s,size=15,anchor="middle",extra=""):
        parts.append(f'<text x="{x}" y="{y}" font-size="{size}" text-anchor="{anchor}" {extra}>'
                     f'{escape(str(s))}</text>')

    def line(x,y,a,b,c="#cbd7de",w=1):
        parts.append(f'<line x1="{x}" y1="{y}" x2="{a}" y2="{b}" stroke="{c}" stroke-width="{w}"/>')

    def point(x,y,c):
        parts.append(f'<circle cx="{x}" cy="{y}" r="3.6" fill="{c}" fill-opacity=".76"/>')

    def rect(x,y,w,h):
        parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="#248784"/>')

    def axis(values,left,right,count=False):
        lo,hi = min(values),max(values)
        if count:
            lo,hi = 0,max(1,hi)
        else:
            padding = .06*(hi-lo) if hi>lo else max(.5,abs(lo)*.05)
            lo,hi = lo-padding,hi+padding
        if not math.isfinite(hi-lo) or hi<=lo:
            raise ValueError("坐标跨度无法表示，请调整单位")
        convert = lambda v: round(left+(v-lo)/(hi-lo)*(right-left),4)
        steps = min(5,hi) if count else 5
        ticks = [lo+(hi-lo)*(i/steps) for i in range(steps+1)]
        if count:
            ticks = list(map(round,ticks))
        return convert,ticks

    guide = {"bar":"Count by category", "box":"Median, IQR and 1.5 IQR whiskers",
             "mean":"Mean +/- 1 "+spec.get("error","sd").upper()+" (n=1: point only)",
             "hist":"Equal-width bins, final right edge included",
             "scatter":"Each marker is an observation", "line":"Mean at each observed x"}
    text(34,40,label(spec.get("title") or kind.capitalize(),60),24,"start")
    text(34,74,f"n = {n}    |    {excluded} excluded    |    {guide[kind]}",16,"start")
    items = [r for rows in groups.values() for r in rows]
    info = geom.get("groups",[])
    if kind=="bar":
        xs = [g["n"] for g in info]
    elif kind=="mean":
        xs = [g["mean"]+d*(g["half_width"] or 0) for g in info for d in (-1,1)]
    elif kind=="box":
        xs = [r["y"] for r in items]
    else:
        xs = geom["edges"] if kind=="hist" else [r["x"] for r in items]
    X,xticks = axis(xs,x0,x1,kind=="bar")
    for x in xticks:
        line(X(x),y0,X(x),y1)
        text(X(x),y1+25,f"{x:.6g}")
    text((x0+x1)/2,height-27,label("Count" if kind=="bar" else labels["y" if horizontal else "x"],56),18)
    if horizontal:
        if "group" in labels:
            text(35,109,label(labels["group"],26),15,"start")
        for i,g in enumerate(info):
            y = y0+(i+.5)*(y1-y0)/len(info)
            name = label(g["group"],17) if g["group"] is not None else "All"
            text(x0-14,y+5,f"{name}  (n={g['n']})",14,"end")
            if kind=="bar":
                rect(x0,y-11,X(g["n"])-x0,22)
            elif kind=="box":
                line(X(g["whislo"]),y,X(g["whishi"]),y,"#195c63",2)
                rect(X(g["q1"]),y-10,X(g["q3"])-X(g["q1"]),20)
                line(X(g["med"]),y-13,X(g["med"]),y+13,"#0b3246",3)
                for v in g["fliers"]:
                    point(X(v),y,"#c75639")
            else:
                mu,delta = g["mean"],g["half_width"]
                if delta is not None:
                    line(X(mu-delta),y,X(mu+delta),y,"#1d648b",2)
                    for x in (mu-delta,mu+delta):
                        line(X(x),y-6,X(x),y+6,"#1d648b",2)
                point(X(mu),y,"#073859")
    else:
        if kind=="line":
            ys = [p["mean"] for g in info for p in g["points"]]
        else:
            ys = geom["counts"] if kind=="hist" else [r["y"] for r in items]
        Y,yticks = axis(ys,y1,y0,kind=="hist")
        for y in yticks:
            line(x0,Y(y),x1,Y(y))
            text(x0-12,Y(y)+5,f"{y:.6g}",14,"end")
        center = (y0+y1)/2
        text(23,center,label(labels.get("y","Count"),34),16,extra=f'transform="rotate(-90 23 {center})"')
        if kind=="hist":
            edges = geom["edges"]
            for a,b,c in zip(edges,edges[1:],geom["counts"]):
                rect(X(a),Y(c),max(.1,(X(b)-X(a))*.98),y1-Y(c))
        else:
            colors = ("#186da0","#c85c22","#17826a","#854da5","#9e3357","#6a7528",
                      "#343793","#855844","#e6981f","#431842","#198995","#8f844a")
            if "group" in labels:
                text(930,110,label(labels["group"],26),15,"start")
            for i,(group,rows) in enumerate(groups.items()):
                color = colors[i]
                if group is not None:
                    point(925,138+i*30,color)
                    text(942,143+i*30,f"{label(group,16)} (n={len(rows)})",14,"start")
                if kind=="line":
                    points = [(X(p["x"]),Y(p["mean"])) for p in info[i]["points"]]
                    for (x,y),(a,b) in zip(points,points[1:]):
                        line(x,y,a,b,color,2)
                else:
                    points = [(X(r["x"]),Y(r["y"])) for r in rows]
                for x,y in points:
                    point(x,y,color)
    line(x0,y1,x1,y1,"#587484")
    line(x0,y0,x0,y1,"#587484")
    path.write_text("\n".join(parts+["</svg>"]),encoding="utf-8")
    return "标准库 SVG，"+guide[kind]


def portable(path, geom, rows, labels):
    """Render the same primitives and data as the five opt-in Agg charts."""
    from plot_layout import build
    key = {}

    def label(s,limit=36):
        s = str(s)
        if s.isascii() and s.isprintable() and 0<len(s)<=limit:
            return s
        if s not in key.values():
            alias = f"[L{len(key)+1}]"
            while alias in labels or alias in key:
                alias = "["+alias+"]"
            key[alias] = s
        return next(k for k,v in key.items() if v==s)

    geom.update(backend="stdlib-svg",font="sans-serif",label_key=key)
    c = build(geom,rows,label)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {c.width} {c.height}" '
             f'width="{c.width}" height="{c.height}" font-family="sans-serif">',
             '<rect width="100%" height="100%" fill="white"/>']
    layers = {"polygon":1,"line":3,"dot":4,"text":10}
    for op,*args in sorted(c.items,key=lambda item:layers[item[0]]):
        if op=="text":
            x,y,s,size,anchor,col,bold = args
            align = {"left":"start","right":"end","center":"middle"}[anchor]
            weight = "bold" if bold else "normal"
            parts.append(f'<text x="{x}" y="{y}" font-size="{size}" text-anchor="{align}" '
                         f'dominant-baseline="middle" fill="{col}" font-weight="{weight}">{escape(s)}</text>')
        elif op=="line":
            x,y,a,b,col,lw,dash = args
            fmt = 'stroke-dasharray="7,5"' if dash else ""
            parts.append(f'<line x1="{x}" y1="{y}" x2="{a}" y2="{b}" stroke="{col}" stroke-width="{lw}" {fmt}/>')
        elif op=="polygon":
            points,col = args
            xy = " ".join(f"{x},{y}" for x,y in points)
            parts.append(f'<polygon fill="{col}" points="{xy}"/>')
        else:
            x,y,r,col = args
            parts.append(f'<circle cx="{x}" cy="{y}" r="{r}" fill="{col}" stroke="white" stroke-width=".75"/>')
    path.write_text("\n".join(parts+["</svg>"]),encoding="utf-8")
