"""Proving Ground lab engine. Standard library only; runs on Python 3.9 and later.

Code owns the simulation. A model (Jev) may only supply or refine the chance that a
simulated person picks one option over another; it never decides what an option leads to,
whether a step passed, or whether a gate is met.

Modules
  world      the Decision Map as data: load, validate, compile
  proof      the proof ledger: what has been observed on the real product, per cell
  sim        the crowd: seeded, replayable Monte Carlo over the map
  jevplan    decision cards and question templates for Jev, and the reader for its answers
  calibrate  compare the crowd's predictions with what real people did
  gates      the lab bar: binary gates, never a score
  pack       the run pack and event stream the console reads
"""

__all__ = ["world", "proof", "sim", "jevplan", "calibrate", "gates", "pack"]
