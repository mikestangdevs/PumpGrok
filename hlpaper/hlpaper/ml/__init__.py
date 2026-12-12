"""Offline tabular meta-labeler. CPU only.

The dataset, triple-barrier labels, purged walk-forward split, and metrics run
with the standard library. LightGBM is an optional extra (`hlpaper[ml]`) and is
imported only when a fit asks for it. There is no network call and no order path.
"""

from .train import evaluate_ledger

__all__ = ["evaluate_ledger"]
