#!/usr/bin/env python3
"""Make the Amazon placement panels and the Stack Overflow cumulative-time plot."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from generate_main4_cancellation_paper import audit_cells
from plot_main5_matched import CUMULATIVE_CASE, cumulative, read_summary

ROOT = Path(__file__).resolve().parents[1]
FIGURES = ROOT / "paper/figures"
STYLE = r"""
\begingroup
\definecolor{plotInk}{HTML}{273743}
\definecolor{plotRule}{HTML}{B9C3C8}
\definecolor{plotGrid}{HTML}{DAE1E3}
\definecolor{plotBlue}{HTML}{245873}
\definecolor{plotCopper}{HTML}{AD613B}
\definecolor{plotTeal}{HTML}{126D65}
\definecolor{plotPurple}{HTML}{736183}
\begin{tikzpicture}[x=1pt,y=1pt,line cap=round,line join=round,inner sep=0pt,
  text=plotInk,font=\sffamily\fontsize{7.2}{8.4}\selectfont,
  tick/.style={font=\sffamily\fontsize{6.6}{7.2}\selectfont},
  title/.style={font=\sffamily\bfseries\fontsize{7.3}{8.2}\selectfont}]
"""
END = "\\end{tikzpicture}\n\\endgroup\n"


def pt(x, y):
    return f"({x:.3f},{y:.3f})"


def line(style, points):
    return "\\draw[" + style + "] " + " -- ".join(pt(x, y) for x, y in points) + ";"


def node(x, y, label, style=""):
    return rf"\node[{style}] at {pt(x,y)} {{{label}}};"


def axes(x, y, width, height, ymin, ymax, ticks):
    out = []
    for value in ticks:
        tick = y + (value-ymin) / (ymax-ymin) * height
        if tick > y:
            out.append(line("plotGrid,line width=.28pt", [(x,tick),(x+width,tick)]))
        out.append(node(x-3,tick,f"{value:g}","tick,anchor=east"))
    out.append(line("plotRule,line width=.4pt", [(x,y+height),(x,y),(x+width,y)]))
    return out


def marker(x, y, color, square=False):
    if square:
        return rf"\draw[{color},fill=white,line width=.75pt] {pt(x-1.3,y-1.3)} rectangle {pt(x+1.3,y+1.3)};"
    return rf"\fill[{color}] {pt(x,y)} circle[radius=1.45pt];"


def placement_figure(cells):
    out = [STYLE, node(7,67,"Target latency (ms)","rotate=90"),
           node(135,0,r"Within-batch cancellation (\%)")]
    placements = (("concentrated","plotBlue",False),("dispersed","plotCopper",True))
    for x, (place,color,square) in zip((68,152),placements,strict=True):
        style = color + (",dashed" if square else "")
        out.extend([line(style, [(x-5,130),(x+5,130)]), marker(x,130,color,square),
                    node(x+8,130,place.capitalize(),"anchor=west")])
    panels = [("full-fused","Fused",32,79,0,60,(0,30,60)),
              ("full-fused-pruned","Fused-Pruned",151,79,0,60,(0,30,60)),
              ("static","Static",32,23,350,480,(360,400,440,480)),
              ("static-net","Static-Net",151,23,350,480,(360,400,440,480))]
    width, height = 84, 32
    for method,title,x,y,ymin,ymax,ticks in panels:
        out.append(node(x+width/2,y+height+7,title,"title"))
        out.extend(axes(x,y,width,height,ymin,ymax,ticks))
        for pct in (0,10,30,50):
            at = x + 4 + (width-8) * pct/50
            out.append(line("plotRule,line width=.4pt",[(at,y),(at,y-1.5)]))
            if y == 23:
                out.append(node(at,y-3,f"{pct}","tick,anchor=north"))
        for place,color,square in placements:
            points, details = [], []
            for pct in (0,10,30,50):
                record = cells[place,method,pct]
                mu, sd = record["mean_target_ms"], record["replay_mean_sd_ms"]
                if not ymin <= mu-sd <= mu+sd <= ymax:
                    raise ValueError(f"{method}/{place}/{pct}: error bar outside axis")
                cx = x + 4 + (width-8) * pct/50 + (1.3 if square else -1.3)
                cy = y + (mu-ymin)/(ymax-ymin)*height
                err = sd/(ymax-ymin)*height
                points.append((cx,cy))
                details.append(line(f"{color},line width=.55pt",[(cx,cy-err),(cx,cy+err)]))
                for end in (cy-err,cy+err):
                    details.append(line(f"{color},line width=.55pt",[(cx-1.9,end),(cx+1.9,end)]))
                details.append(marker(cx,cy,color,square))
            style = color + ",line width=.85pt" + (",dash pattern=on 2.2pt off 1.5pt" if square else "")
            out.append(line(style,points))
            out.extend(details)
    return "\n".join(out) + "\n" + END


def prefix_figure(series):
    methods = [("full-fused-pruned","Fused-Pruned","plotTeal","solid",2.6),
               ("static-pruned","Static-Pruned","plotPurple","dash pattern=on 3.4pt off 1.4pt",4.2),
               ("static-net-pruned","Static-Net-Pruned","plotBlue","densely dotted",6.1),
               ("luo-edge","Luo-Edge","plotCopper","dash pattern=on 4pt off 1.4pt on 1pt off 1.4pt",10.4)]
    out = [STYLE,node(4,55,"Cumulative time (s)","rotate=90"),node(103,0,"Daily checkpoints replayed")]
    for x,width,n,ymax,xticks,yticks,title in [
            (25,49,12,.9,(0,6,12),(0,.4,.8),"First 12 days"),
            (96,54,168,11,(0,84,168),(0,5,10),"Full replay")]:
        y,height = 18,65
        out.append(node(x+width/2,y+height+7,title,"title"))
        out.extend(axes(x,y,width,height,0,ymax,yticks))
        for k in xticks:
            at=x+width*k/n
            out.extend([line("plotRule,line width=.4pt",[(at,y),(at,y-1.5)]),
                        node(at,y-3,f"{k}","tick,anchor=north")])
        for method,name,color,style,label_y in methods:
            values=series[method][:n+1]
            if len(values)!=n+1 or not all(0<=val<=ymax for val in values):
                raise ValueError(f"Unexpected prefix range for {method}/{n}")
            coords=[(x+width*k/n, y+height*value/ymax) for k,value in enumerate(values)]
            out.append(line(color+","+style+",line width=.95pt",coords))
            if n == 168:
                end_x,end_y=coords[-1]
                ly=y+height*label_y/ymax
                out.extend([rf"\fill[{color}] {pt(end_x,end_y)} circle[radius=1.15pt];",
                            line(color+",line width=.4pt",[(end_x+1,end_y),(end_x+6,ly),(end_x+8,ly)]),
                            node(end_x+10,ly,name,"tick,anchor=west,text="+color),
                            node(238,ly,f"{values[-1]:.2f}","tick,anchor=east,text="+color)])
        if n==168:
            out.append(node(238,y+height+7,"Total (s)","tick,anchor=east"))
    return "\n".join(out) + "\n" + END


def write_figure(output, stem, drawing):
    tex = output/f"{stem}.tex"
    tex.write_text("% Generated by scripts/plot_placement_and_prefixes.py\n"+drawing)
    with tempfile.TemporaryDirectory() as scratch:
        d=Path(scratch)
        source=r"\documentclass[tikz,border=1pt]{standalone}"+"\n"+r"\begin{document}"+"\n"+drawing+r"\end{document}"
        (d/"figure.tex").write_text(source)
        subprocess.run(["pdflatex","-interaction=batchmode","-halt-on-error","figure.tex"],
                       cwd=d, check=True, stdout=subprocess.DEVNULL)
        (output/f"{stem}.pdf").write_bytes((d/"figure.pdf").read_bytes())


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cancellation",type=Path,default=ROOT/".build/vldb2027-main4-cancellation")
    p.add_argument("--matched",type=Path,default=ROOT/".build/vldb2027-main5-matched-static")
    p.add_argument("--output",type=Path,default=FIGURES)
    args=p.parse_args()
    cells=audit_cells(args.cancellation.resolve())
    protocol=json.loads((args.matched/"protocol.json").read_text())
    means=cumulative(args.matched,protocol,read_summary(args.matched,protocol))
    args.output.mkdir(parents=True,exist_ok=True)
    write_figure(args.output,"placement-cancellation",placement_figure(cells))
    write_figure(args.output,"refresh-prefixes",prefix_figure(means))
    print(f"Plotted {len(cells)} verified placement cells and {len(means)} cumulative curves for {CUMULATIVE_CASE}.")


if __name__ == "__main__":
    main()
