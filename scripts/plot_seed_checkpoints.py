#!/usr/bin/env python3
"""Render per-checkpoint seed and discovery tradeoffs from the two profiled replays."""

import argparse
import csv
from pathlib import Path
from statistics import median
import subprocess
import tempfile


def phase_times(directory, method, n):
    times = []
    prefix = f"{method}.profile"
    for suffix, field in (("seeds", "seed_us"), ("phases", "closure_us")):
        with (directory / f"{prefix}.{suffix}.csv").open() as stream:
            rows = list(csv.DictReader(stream))
        if [(int(row["run"]), int(row["batch"])) for row in rows] != [
            (0, batch) for batch in range(1, n + 1)
        ]:
            raise ValueError(f"Unexpected profile checkpoints in {directory}/{prefix}.{suffix}.csv")
        times.append([float(row[field]) / 1000 for row in rows])
    return list(zip(*times, strict=True))


def panel(results, case, n, title, position, color, xmax, ymax, xticks, yticks):
    exact = phase_times(results / case, "fused-pruned", n)
    endpoint = phase_times(results / case, "fused-pruned-endpoints", n)
    pairs = [(s - t, v - u) for (s, u), (t, v) in zip(exact, endpoint, strict=True)]
    if any(not (0 <= x <= xmax and 0 <= y <= ymax) for x, y in pairs):
        raise ValueError(f"Axis limits exclude a checkpoint in {case}")
    margins = [y - x for x, y in pairs]
    print(f"{case}: {sum(delta > 0 for delta in margins)}/{n} positive, median {median(margins):.2f} ms")
    coordinates = " ".join(f"({x:.7f},{y:.7f})" for x, y in pairs)
    return rf"""
\begin{{axis}}[at={{({position}mm,0)}}, anchor=south west, title={{{title}}},
  xmax={xmax},ymax={ymax},xtick={{{xticks}}},ytick={{{yticks}}}]
\addplot[gray,dashed,line width=.5pt] coordinates {{(0,0) ({xmax},{xmax})}};
\addplot[only marks,mark=*,mark size=.9pt,color={color},mark options={{fill opacity=.65}}]
coordinates {{{coordinates}}};
\end{{axis}}
"""


def main():
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=root / ".build/vldb2027-seed-ablation")
    parser.add_argument("--output", type=Path, default=root / "paper/figures/seed_checkpoints.pdf")
    args = parser.parse_args()
    plots = panel(args.results, "stackoverflow-b1d", 112, "Stack Overflow 2015", 0,
                  "navy", 7, 18, "0,2,4,6", "0,5,10,15")
    plots += panel(args.results, "wikitalk-2007-w7d-b1d", 56, "WikiTalk", 42,
                   "copper", 40, 140, "0,10,20,30,40", "0,40,80,120")
    source = r"""\documentclass[border=1.4pt]{standalone}
\usepackage{pgfplots}
\pgfplotsset{compat=1.17}
\definecolor{navy}{HTML}{245873}
\definecolor{copper}{HTML}{AD613B}
\begin{document}
\begin{tikzpicture}[font=\sffamily\fontsize{7}{8}\selectfont]
\pgfplotsset{every axis/.append style={scale only axis,width=32mm,height=22mm,
  xmin=0,ymin=0,axis lines*=left,tick align=outside,tick style={gray},
  ticklabel style={font=\sffamily\fontsize{6.5}{7.5}\selectfont},major tick length=1.7pt,
  title style={font=\sffamily\bfseries\fontsize{7}{8}\selectfont,yshift=-2pt},
  ymajorgrids,grid style={gray!20},axis line style={gray}}}
""" + plots + r"""
\node at (36mm,-7mm) {Extra seed time (ms)};
\node[rotate=90] at (-7mm,11mm) {Closure time saved (ms)};
\end{tikzpicture}
\end{document}
"""
    with tempfile.TemporaryDirectory() as work:
        directory = Path(work)
        (directory / "figure.tex").write_text(source)
        build = subprocess.run(["pdflatex", "-halt-on-error", "-interaction=nonstopmode", "figure.tex"],
                               cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if build.returncode:
            raise RuntimeError(build.stdout[-3000:])
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes((directory / "figure.pdf").read_bytes())


if __name__ == "__main__":
    main()
