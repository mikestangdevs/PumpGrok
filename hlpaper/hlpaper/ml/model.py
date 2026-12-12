"""LightGBM when it is installed, otherwise a pure-Python logistic fit.

The base environment does not depend on LightGBM. Importing this module does
not import it either.
"""

from __future__ import annotations

import math

LOGISTIC = "logistic"
LIGHTGBM = "lightgbm"


def backend_name() -> str:
    return LIGHTGBM if _lightgbm() is not None else LOGISTIC


def fit_proba(
    train_x: list[list[float]],
    train_y: list[int],
    test_x: list[list[float]],
) -> tuple[str, list[float], list[float]]:
    """Return the backend name plus train and test probabilities of class 1."""
    booster = _lightgbm()
    if booster is not None and len(set(train_y)) > 1:
        model = booster.LGBMClassifier(
            n_estimators=40,
            learning_rate=0.05,
            num_leaves=7,
            subsample=1.0,
            colsample_bytree=1.0,
            random_state=7,
            verbosity=-1,
            n_jobs=1,
            device="cpu",
        )
        model.fit(train_x, train_y)
        train_p = [float(row[1]) for row in model.predict_proba(train_x)]
        test_p = [float(row[1]) for row in model.predict_proba(test_x)]
        return LIGHTGBM, train_p, test_p
    train_p = _logistic(train_x, train_y, train_x)
    test_p = _logistic(train_x, train_y, test_x)
    return LOGISTIC, train_p, test_p


def _lightgbm() -> object | None:
    try:
        import lightgbm
    except ImportError:
        return None
    return lightgbm


def _logistic(
    train_x: list[list[float]],
    train_y: list[int],
    scored: list[list[float]],
) -> list[float]:
    if not train_x or not scored:
        return [0.5 for _ in scored]
    if len(set(train_y)) < 2:
        constant = float(train_y[0])
        return [constant for _ in scored]
    means, scales = _scale(train_x)
    width = len(train_x[0]) + 1
    weights = [0.0] * width
    learning = 0.2
    penalty = 0.001
    for _ in range(300):
        grad = [0.0] * width
        for row, label in zip(train_x, train_y, strict=True):
            scaled = _apply(row, means, scales)
            pred = _sigmoid(_dot(weights, scaled))
            err = pred - float(label)
            for index, value in enumerate(scaled):
                grad[index] += err * value
            grad[-1] += err
        inv = 1.0 / len(train_x)
        for index in range(width - 1):
            weights[index] -= learning * (grad[index] * inv + penalty * weights[index])
        weights[-1] -= learning * grad[-1] * inv
    return [_sigmoid(_dot(weights, _apply(row, means, scales))) for row in scored]


def _scale(rows: list[list[float]]) -> tuple[list[float], list[float]]:
    width = len(rows[0])
    means = [0.0] * width
    for row in rows:
        for index, value in enumerate(row):
            means[index] += value
    inv = 1.0 / len(rows)
    means = [item * inv for item in means]
    scales = [0.0] * width
    for row in rows:
        for index, value in enumerate(row):
            scales[index] += (value - means[index]) ** 2
    scales = [math.sqrt(item * inv) or 1.0 for item in scales]
    return means, scales


def _apply(row: list[float], means: list[float], scales: list[float]) -> list[float]:
    return [(value - mean) / scale for value, mean, scale in zip(row, means, scales, strict=True)]


def _dot(weights: list[float], scaled: list[float]) -> float:
    total = weights[-1]
    for weight, value in zip(weights, scaled, strict=False):
        total += weight * value
    return total


def _sigmoid(value: float) -> float:
    if value >= 20:
        return 1.0
    if value <= -20:
        return 0.0
    return 1.0 / (1.0 + math.exp(-value))
