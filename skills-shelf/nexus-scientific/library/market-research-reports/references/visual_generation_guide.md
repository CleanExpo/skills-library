# Visual Guide for Market Research Reports

Guidance for producing charts and diagrams in market research reports. All figures are drawn with code (matplotlib, TikZ, Graphviz or Mermaid) so that every number on a figure comes from the report's own data. Do not use external AI image-generation services.

---

## Overview

Market research reports should start with **5-6 essential visuals** to establish the analytical framework. Additional visuals can be added while writing specific sections.

### Core visuals (create first, priority 1-6)

1. **Market Growth Trajectory Chart** - market size over time, historical and projected bars, CAGR annotation
2. **TAM/SAM/SOM Diagram** - concentric circles for the market opportunity
3. **Porter's Five Forces** - centre box with four surrounding forces and High/Medium/Low ratings
4. **Competitive Positioning Matrix** - 2x2 matrix with competitors plotted as labelled circles
5. **Risk Heatmap** - impact against probability, colour graded from green to red
6. **Executive Summary Panel** (optional) - key metrics (market size, growth rate, competitive landscape) laid out as a one-page summary figure

### Extended visuals (create as needed, priority 7+)

- Regional breakdown charts
- Segment analysis and segment growth comparison
- Industry ecosystem and market structure diagrams
- Driver impact matrix, PESTLE diagram, industry trends timeline
- Market share chart and strategic group map
- Customer segmentation, segment attractiveness matrix, customer journey map
- Technology roadmap and innovation/adoption curve
- Regulatory timeline
- Risk mitigation framework
- Opportunity matrix and recommendation priority matrix
- Implementation timeline (Gantt) and milestone tracker
- Financial projections and scenario analysis

### Tool selection

| Visual type | Draw with | Rationale |
|-------------|-----------|-----------|
| Charts (bar, line, pie, heatmap) | matplotlib | Precise data representation |
| Diagrams (flow, structure) | Graphviz, Mermaid or TikZ | Clear technical layouts |
| Matrices (2x2, positioning) | matplotlib or TikZ | Strategic frameworks |
| Timelines and Gantt charts | matplotlib or TikZ | Sequential information |
| Summary panels | matplotlib or TikZ | Key figures at a glance |

---

## Visual naming convention

### Core visuals
```
figures/
├── 01_market_growth_trajectory.png      # PRIORITY 1
├── 02_tam_sam_som.png                   # PRIORITY 2
├── 03_porters_five_forces.png           # PRIORITY 3
├── 04_competitive_positioning.png       # PRIORITY 4
├── 05_risk_heatmap.png                  # PRIORITY 5
└── 06_exec_summary_panel.png            # PRIORITY 6 (optional)
```

### Extended visuals
```
figures/
├── 07_industry_ecosystem.png
├── 08_regional_breakdown.png
├── 09_segment_growth.png
├── 10_driver_impact_matrix.png
├── 11_pestle_analysis.png
├── 12_trends_timeline.png
├── 13_market_share.png
├── 14_strategic_groups.png
├── 15_customer_segments.png
├── 16_segment_attractiveness.png
├── 17_customer_journey.png
├── 18_technology_roadmap.png
├── 19_innovation_curve.png
├── 20_regulatory_timeline.png
├── 21_risk_mitigation.png
├── 22_opportunity_matrix.png
├── 23_recommendation_priority.png
├── 24_implementation_timeline.png
├── 25_milestone_tracker.png
├── 26_financial_projections.png
└── 27_scenario_analysis.png
```

---

## Drawing guidance for the core visuals

- **Market growth trajectory:** bar chart, historical years in dark blue and projected years in light blue, a vertical dashed line between the last actual and first forecast year, data labels on each bar, CAGR annotation, y-axis in billions of USD.
- **TAM/SAM/SOM:** three concentric circles (matplotlib patches or TikZ), outer circle TAM, middle SAM, inner SOM, each labelled with the acronym, full name and value; blue gradient from darkest outer to lightest inner.
- **Porter's Five Forces:** a centre box "Competitive Rivalry" with four surrounding boxes (new entrants top, suppliers left, buyers right, substitutes bottom) joined by arrows; colour code ratings (High red, Medium yellow, Low green).
- **Competitive positioning matrix:** scatter plot on two labelled axes with quadrant labels; circle size shows market share or revenue.
- **Risk heatmap:** grid with Impact on the x-axis and Probability on the y-axis, green to red gradient, each risk plotted as a labelled point.

Take every value from the report's own sourced data, and keep the plotting script next to the figure so it can be regenerated.

---

## Quality checklist

Before including visuals in the report, verify:

- [ ] All text is readable at intended size
- [ ] Colors are consistent across all visuals
- [ ] Color scheme is colorblind-friendly
- [ ] Data labels are accurate
- [ ] Legends are clear and complete
- [ ] Titles are descriptive
- [ ] Sources are noted where applicable
- [ ] Resolution is 300 DPI or higher
- [ ] File format is PNG
- [ ] Naming convention is followed
