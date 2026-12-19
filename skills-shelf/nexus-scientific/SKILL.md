---
name: nexus-scientific
description: "Entry point for 146 vendored scientific research skills (K-Dense). Use for ANY task in bioinformatics and genomics, cheminformatics and drug discovery, proteomics, structural biology, clinical research and medical imaging, materials and computational chemistry, physics, astronomy and quantum, statistics and scientific ML, geospatial science, and the research workflow itself (literature review, experimental design, peer review, grants, writing). Routes to ONE sub-skill; never loads all 146."
license: MIT (upstream K-Dense-AI/scientific-agent-skills)
---

# nexus-scientific

The estate's scientific research library. 146 curated skills covering scientific
libraries, 100+ databases, and research workflows — vendored from
[K-Dense-AI/scientific-agent-skills](https://github.com/K-Dense-AI/scientific-agent-skills)
(MIT) and distributed to every machine through the skills-library hub.

This file is a **router**. It is the only thing in the global skill roster; the 146
sub-skills live under `library/` and are checked out on demand, per the Library
doctrine in `~/.claude/CLAUDE.md` §6.

## Routing protocol

1. **Find the skill.** Grep the index — never read it whole:

   ```sh
   grep -i -E 'rna-seq|single.cell' "$HOME/.claude/skills/nexus-scientific/library/INDEX.md"
   ```

   `library/INDEX.md` is a `| dir | what it does |` table over all 146. Match on the
   library name, the database name, the method, or the deliverable.

2. **Check out ONE.** Read `library/<dir>/SKILL.md` and follow it exactly. It may
   point at its own `references/`, `scripts/`, or `examples/` — read those only when
   that skill tells you to.

3. **Check in.** When it has served its purpose, stop re-reading it. Do not
   summarise the sub-skill back to the user; do the work it describes.

**Never** read more than one sub-skill speculatively, and never `cat` `library/`
wholesale — that is 23 MB and will bury the session.

If the grep returns nothing, say so and fall back to normal tool use. A miss is a
real answer; do not force an unrelated skill onto the task.

## Domain quick-map

One hop for the common asks. Anything not listed here → grep `INDEX.md`.

| If the task is about | Start at |
|---|---|
| Single-cell / scRNA-seq | `scanpy`, `anndata`, `scvi-tools`, `scvelo`, `cellxgene-census` |
| Bulk RNA-seq / DE | `bulk-rnaseq`, `pydeseq2`, `pathway-enrichment` |
| Sequences, alignments, variants | `biopython`, `pysam`, `scikit-bio`, `phylogenetics`, `gget` |
| Cheminformatics / molecules | `rdkit`, `datamol`, `molfeat`, `medchem`, `deepchem` |
| Docking, binding, protein structure | `diffdock`, `esm`, `molecular-dynamics`, `torchdrug` |
| Proteomics / mass spec | `pyopenms`, `matchms` |
| Clinical / EHR / trials | `pyhealth`, `clinical-decision-support`, `clinical-reports`, `treatment-plans` |
| Medical imaging / pathology | `pydicom`, `histolab`, `pathml`, `imaging-data-commons` |
| Stats, Bayesian, survival, power | `statsmodels`, `pymc`, `scikit-survival`, `statistical-power`, `statistical-analysis` |
| ML / interpretability / forecasting | `scikit-learn`, `pytorch-lightning`, `shap`, `timesfm-forecasting`, `transformers` |
| Physics, quantum, symbolic maths | `astropy`, `qiskit`, `pennylane`, `qutip`, `sympy`, `fluidsim` |
| Materials / metabolic modelling | `pymatgen`, `cobrapy`, `pymoo`, `simpy` |
| Geospatial | `geopandas`, `geomaster` |
| Big / columnar data | `polars`, `dask`, `vaex`, `zarr-python`, `lamindb` |
| Literature, citations, prior art | `literature-review`, `paper-lookup`, `research-lookup`, `citation-management`, `pyzotero` |
| Hypotheses, critique, peer review | `hypothesis-generation`, `scientific-critical-thinking`, `peer-review`, `scholar-evaluation` |
| Experimental design | `experimental-design`, `statistical-power` |
| Writing, figures, slides, posters | `scientific-writing`, `scientific-visualization`, `matplotlib`, `seaborn`, `scientific-slides`, `latex-posters` |
| Grants | `research-grants` |
| Documents in / out | `pdf`, `docx`, `xlsx`, `pptx`, `markitdown`, `liteparse` |
| What data/tools exist for X | `get-available-resources`, `database-lookup`, `hugging-science` |

## Estate rules that still bind

The sub-skills are third-party. Estate doctrine wins on conflict:

- **Python runs through `uv`.** Sub-skills quote bare `pip install` / `python x.py`.
  Use `uv run` / `uv pip install` so the environment stays reproducible, per
  [[feedback_full_green_before_handover]]. Never install into system Python.
- **Public-facing words route through `nexus-copywriter`**, then `brand-guardian`.
  A sub-skill writing a paper, abstract, poster, or report does not bypass that gate
  if the output is client- or public-facing.
- **Claims need real sources.** `literature-review` / `paper-lookup` output is
  research substrate, not verified fact — the evidence standard in
  [[feedback_no_false_reporting]] applies. Cite what you actually retrieved.
- **Secrets.** Several sub-skills (`benchling-integration`, `dnanexus-integration`,
  `modal`, `latchbio-integration`, `ginkgo-cloud-lab`, `opentrons-integration`,
  `labarchive-integration`) want API keys. Pull them from 1Password (`op`), never
  hardcode, and check `skills/library/connections.md` first.
- **Credit/compute spend.** Sub-skills that hit paid compute (`modal`,
  `optimize-for-gpu`) or wet-lab / cloud-lab APIs (`adaptyv`, `ginkgo-cloud-lab`,
  `opentrons-integration`, `tamarind`) are real-money or real-world actions. Gate
  them per `autonomy-ladder` — confirm before spending or before anything that moves
  physical lab hardware.

## Provenance and refresh

- Upstream: `K-Dense-AI/scientific-agent-skills`, MIT — see `library/UPSTREAM-LICENSE.md`.
- Pinned commit: `library/UPSTREAM-COMMIT`.
- To pull a newer upstream snapshot:

  ```sh
  sh "$HOME/.claude/skills/nexus-scientific/refresh.sh"
  ```

  It re-vendors `library/`, rewrites `UPSTREAM-COMMIT`, and regenerates `INDEX.md`.
  Review the diff, then commit to skills-library so all machines get it on the next
  `sh ~/.claude/bootstrap.sh`.

Sub-skills are vendored from upstream, with the local changes listed below. Do not
make other edits under `library/` — a refresh overwrites it. Estate-specific behaviour
belongs in this file.

## Local changes to the vendored library

Founder rule (UNI-3835, 10/12/2026): no work goes to an API-key model gateway, so the
AI image and research scripts that called one were removed from `library/`. Removed
sub-skills: `generate-image`, `scientific-schematics` and `infographics`. Removed
scripts: every `generate_schematic*.py`, `generate_image.py`, `generate_infographic*.py`,
`generate_slide_image*.py`, `convert_with_ai.py` and `generate_market_visuals.py`. The
optional Perplexity route in `research-lookup` and the AI image-description examples in
`markitdown` were also removed, and the sub-skills that pointed at the removed tools now
say to draw figures with code. When a task needs a figure, diagram or slide image, draw
it with code (TikZ, matplotlib, Graphviz or Mermaid) from the task's own data. Do not
look for a replacement image-generation service. `refresh.sh` removes these items again
and stops with an error if the pulled upstream snapshot still names the gateway, so a
refresh cannot bring them back unnoticed.

## Retired model names in sub-skills

Some sub-skills show an OpenAI model as a default or example, and OpenAI has retired or
scheduled the shutdown of some of those models. Current cases: gget `openai`, hypogenic
`config_template.yaml`, modal `functions.md`. The full list is `scripts/retired-models.txt`
in skills-library. Before you run code that sets a model, check the name against that list.
If it is on the list, pass a current model explicitly. Never rely on a tool's default model
name. These files are declared in `scripts/skill-freshness-manifest.txt` because `library/`
cannot be edited here.
