"""Every kind of chart, in the order the editor lists them: its data shape, its family and its label.

Adding a kind is one row here (and one in the frontend's `charts/kinds.ts`); a new shape only when its
data has a new form. The family groups kinds drawn alike (axes, a round chart…).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Kind:
    shape: str
    family: str
    lot: int
    label: str


KINDS: dict[str, Kind] = {
    # numbers over time
    "area": Kind("time", "time", 1, "Area"),
    "line": Kind("time", "time", 1, "Line"),
    "step": Kind("time", "time", 1, "Steps"),
    "stacked-area": Kind("time", "time", 1, "Stacked areas"),
    "bar": Kind("time", "time", 1, "Bars over time"),
    "scatter-time": Kind("time", "time", 1, "Points over time"),
    "histogram": Kind("time", "stats", 2, "Histogram"),
    "boxplot": Kind("time", "stats", 3, "Box plot"),
    "candlestick": Kind("time", "time", 3, "Candlesticks"),
    # values by label
    "bars": Kind("categories", "categories", 1, "Bars"),
    "hbars": Kind("categories", "categories", 1, "Horizontal bars"),
    "grouped-bars": Kind("categories", "categories", 1, "Grouped bars"),
    "stacked-bars": Kind("categories", "categories", 1, "Stacked bars"),
    "pie": Kind("categories", "round", 1, "Pie"),
    "donut": Kind("categories", "round", 1, "Donut"),
    "radar": Kind("categories", "round", 1, "Radar"),
    "funnel": Kind("categories", "round", 3, "Funnel"),
    "treemap": Kind("categories", "round", 3, "Treemap"),
    # points (x, y)
    "scatter": Kind("xy", "xy", 2, "Scatter"),
    "bubble": Kind("xy", "xy", 2, "Bubbles"),
    "xy-line": Kind("xy", "xy", 2, "X/Y line"),
    # grids
    "heatmap": Kind("grid", "grid", 2, "Heatmap"),
    "calendar": Kind("calendar", "calendar", 2, "Calendar"),
    # flows
    "sankey": Kind("links", "links", 3, "Sankey"),
}
