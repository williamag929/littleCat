"""
policy.py - how the paddle decides where to go.

* ChaseBallPolicy     the old prototype: follow the ball's current x
* PredictivePolicy    simulate the ball (with wall bounces) to where it will
                      cross the paddle line and wait there; `error` adds a
                      human-like aiming mistake so the cat can miss sometimes
* ImitationPolicy     learns YOUR style from recorded (state, key) pairs with
                      a small softmax regression (numpy only)
* LearnedAimPolicy    starts clueless and learns where the ball lands from its
                      own hits and misses (and from watching yours)
"""

from __future__ import annotations

import json
import math
import os
import random
from typing import List, Optional, Sequence, Tuple

import numpy as np

from .state import TrackedState

LEFT, STAY, RIGHT = -1, 0, 1


def fold(x: float, lo: float, hi: float) -> float:
    """Reflect x into [lo, hi] as a ball bouncing between two walls would."""
    span = hi - lo
    if span <= 0:
        return lo
    m = (x - lo) % (2 * span)
    return lo + (m if m <= span else 2 * span - m)


def straight_landing(s: TrackedState) -> Optional[float]:
    """Where the ball would cross the paddle line if there were no side walls.

    0..1 is the board; outside means it will bounce first. None if unknown.
    """
    r = s.ball_size / 2
    line = s.paddle_y - r
    if abs(s.vy) < 1:
        return None
    t = (line - s.ball_y) / s.vy if s.vy > 0 else (s.ball_y - r + line - r) / -s.vy
    return None if t < 0 else (s.ball_x + s.vx * t - r) / (s.width - 2 * r)


def predict_landing_x(s: TrackedState) -> Optional[float]:
    """Where the ball will cross the paddle line (None if it can't be predicted)."""
    r = s.ball_size / 2
    line = s.paddle_y - r
    if abs(s.vy) < 1:
        return None
    if s.vy > 0:
        t = (line - s.ball_y) / s.vy
    else:  # going up: travel to the top wall and back down
        t = (s.ball_y - r) / -s.vy + (line - r) / -s.vy
    if t < 0:
        return None
    return fold(s.ball_x + s.vx * t, r, s.width - r)


def steer(target: float, paddle_x: float, deadzone: float) -> int:
    diff = target - paddle_x
    if abs(diff) <= deadzone:
        return STAY
    return RIGHT if diff > 0 else LEFT


class ChaseBallPolicy:
    name = "chase"

    def __init__(self, deadzone: float = 6.0):
        self.deadzone = deadzone

    def act(self, s: TrackedState) -> int:
        if not s.visible:
            return STAY
        return steer(s.ball_x, s.paddle_x, self.deadzone)


class PredictivePolicy:
    name = "predict"

    def __init__(self, error: float = 0.0, deadzone: float = 4.0, rng: Optional[random.Random] = None):
        """error: std-dev of the aiming mistake as a fraction of the paddle width."""
        self.error = error
        self.deadzone = deadzone
        self.rng = rng or random.Random()
        self._falling = False
        self._mistake = 0.0

    def act(self, s: TrackedState) -> int:
        if not s.visible:
            return steer(s.width / 2, s.paddle_x, self.deadzone * 3)
        falling = s.vy > 0
        if falling and not self._falling:          # new approach: decide how sloppy this one is
            self._mistake = self.rng.gauss(0, self.error * s.paddle_w) if self.error else 0.0
        self._falling = falling
        target = predict_landing_x(s)
        if target is None:
            return steer(s.ball_x, s.paddle_x, self.deadzone)
        if not falling:                               # ball going away: drift to where it'll come back
            target = 0.5 * target + 0.5 * s.width / 2
        return steer(target + self._mistake, s.paddle_x, self.deadzone)


# ---------------------------------------------------------------- imitation
def features(s: TrackedState) -> np.ndarray:
    """Small, game-size independent description of the situation."""
    pred = predict_landing_x(s)
    pred = s.ball_x if pred is None else pred
    w = max(1.0, s.width)
    return np.array([
        (pred - s.paddle_x) / w,
        (s.ball_x - s.paddle_x) / w,
        1.0 if s.vy > 0 else -1.0,
        s.ball_y / max(1.0, s.height),
        (s.paddle_x - w / 2) / w,
        1.0,
    ], dtype=np.float64)


class ImitationPolicy:
    """Softmax regression over 3 actions, trained on your recorded play."""
    name = "imitation"
    ACTIONS = (LEFT, STAY, RIGHT)

    def __init__(self, max_samples: int = 20000):
        self.X: List[np.ndarray] = []
        self.y: List[int] = []
        self.max_samples = max_samples
        self.W: Optional[np.ndarray] = None
        self.games_recorded = 0

    def record(self, s: TrackedState, action: int):
        if not s.visible:
            return
        self.X.append(features(s))
        self.y.append(self.ACTIONS.index(action))
        if len(self.X) > self.max_samples:
            self.X = self.X[-self.max_samples:]
            self.y = self.y[-self.max_samples:]

    @property
    def trained(self) -> bool:
        return self.W is not None

    def train(self, epochs: int = 300, lr: float = 0.5, l2: float = 1e-3) -> float:
        """Fit the weights. Returns training accuracy."""
        if len(self.X) < 50:
            return 0.0
        X = np.stack(self.X)
        Y = np.eye(3)[np.array(self.y)]
        # balance the classes: people mostly "stay", but moving is what matters
        counts = Y.sum(axis=0) + 1.0
        weights = (Y / counts).sum(axis=1) * len(Y) / 3.0
        W = np.zeros((X.shape[1], 3)) if self.W is None or self.W.shape[0] != X.shape[1] else self.W.copy()
        for _ in range(epochs):
            logits = X @ W
            logits -= logits.max(axis=1, keepdims=True)
            P = np.exp(logits)
            P /= P.sum(axis=1, keepdims=True)
            grad = X.T @ ((P - Y) * weights[:, None]) / len(X) + l2 * W
            W -= lr * grad
        self.W = W
        return float(((X @ W).argmax(axis=1) == np.array(self.y)).mean())

    def act(self, s: TrackedState) -> int:
        if self.W is None or not s.visible:
            return STAY
        return self.ACTIONS[int((features(s) @ self.W).argmax())]

    # persistence --------------------------------------------------------
    def to_dict(self) -> dict:
        return {"schema": "littlecat.imitation/v1", "games_recorded": self.games_recorded,
                "W": self.W.tolist() if self.W is not None else None,
                "samples": len(self.X)}

    def save(self, path: str):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f)

    @classmethod
    def load(cls, path: str) -> "ImitationPolicy":
        p = cls()
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if data.get("W") is not None:
                    p.W = np.array(data["W"], dtype=np.float64)
                p.games_recorded = int(data.get("games_recorded", 0))
            except Exception:
                pass
        return p


# ---------------------------------------------------------------- learning by playing
class LearnedAimPolicy:
    """Learns where to wait for the ball, one ball at a time.

    Nobody tells it about wall bounces. For each kind of shot (a knot on the
    straight_landing axis) it keeps a belief of where the ball ends up and how
    confident it is:
      * the belief moves towards where the ball really landed
      * a hit (+1) raises the confidence, a miss (-1) lowers it a little (much
        less than a hit raises it, or a beginner would only ever get shakier)
    Low confidence means shaky paws, so it plays better only where it earned it.
    """
    name = "learned"
    LO, HI, KNOTS = -2.5, 3.5, 25
    MIN_FRAMES = 6        # right after a bounce the measured speed still mixes before and after
    LEARN = 0.22          # how far one ball moves the belief
    GAIN, LOSS = 0.10, 0.03   # how far a hit / a miss moves the confidence
    SHAKY, STEADY = 0.6, 0.15   # aiming mistake (paddle widths) at confidence 0 and 1

    def __init__(self, rng: Optional[random.Random] = None, deadzone: float = 4.0):
        self.rng = rng or random.Random()
        self.deadzone = deadzone
        # Kitten instinct: lean towards where the ball is heading, no idea about walls
        heading = np.clip(np.linspace(self.LO, self.HI, self.KNOTS), 0, 1)
        self.belief = 0.5 + 0.6 * (heading - 0.5)
        self.confidence = np.zeros(self.KNOTS)
        self.balls = 0
        self.scores = {}                          # style -> average hits per game (see arcade.py)
        self.new_ball()

    def new_ball(self):
        self._stretches: List[list] = []          # [landing guess, frames seen] per straight stretch
        self._direction = None
        self._noise = self.rng.gauss(0, 1)

    def _knots(self, z: float) -> Tuple[int, float]:
        pos = (min(max(z, self.LO), self.HI) - self.LO) / (self.HI - self.LO) * (self.KNOTS - 1)
        i = min(int(pos), self.KNOTS - 2)
        return i, pos - i

    def _read(self, table: np.ndarray, z: float) -> float:
        i, f = self._knots(z)
        return float(table[i] * (1 - f) + table[i + 1] * f)

    def watch(self, s: TrackedState):
        """Remember the shot while the ball flies (also while someone else plays)."""
        z = straight_landing(s) if s.visible else None
        if z is None:
            return
        direction = (s.vx > 0, s.vy > 0)
        if direction != self._direction:
            self._stretches.append([z, 1])
            self._direction = direction
        elif self._stretches[-1][1] < self.MIN_FRAMES:   # then keep it: the frame at the next bounce is bad too
            self._stretches[-1] = [z, self._stretches[-1][1] + 1]

    def learn(self, landing: float, reward: float):
        """The ball reached the paddle line at `landing` (0..1). reward: +1 hit, -1 miss."""
        for z, frames in self._stretches:
            if frames < self.MIN_FRAMES:
                continue
            i, f = self._knots(z)
            error = landing - self._read(self.belief, z)
            goal, rate = (1.0, self.GAIN) if reward > 0 else (0.0, self.LOSS)
            learn = self.LEARN * (1 - 0.9 * self._read(self.confidence, z))   # mastered shots barely change
            for k, w in ((i, 1 - f), (i + 1, f)):
                self.belief[k] += learn * 2 * w * error
                self.confidence[k] += rate * abs(reward) * w * (goal - self.confidence[k])
        self.balls += 1
        self.new_ball()

    def act(self, s: TrackedState) -> int:
        if not s.visible:
            return steer(s.width / 2, s.paddle_x, self.deadzone * 3)
        z = straight_landing(s)
        if z is None:
            return STAY
        r = s.ball_size / 2
        target = r + self._read(self.belief, z) * (s.width - 2 * r)
        if s.vy <= 0:                                  # ball going away: drift to where it'll come back
            target = 0.5 * target + 0.5 * s.width / 2
        sloppy = self.SHAKY + (self.STEADY - self.SHAKY) * self._read(self.confidence, z)
        return steer(target + self._noise * sloppy * s.paddle_w, s.paddle_x, self.deadzone)

    # persistence --------------------------------------------------------
    def save(self, path: str):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"schema": "littlecat.learned_aim/v1", "belief": self.belief.round(4).tolist(),
                       "confidence": self.confidence.round(4).tolist(), "balls": self.balls,
                       "scores": self.scores}, f)

    @classmethod
    def load(cls, path: str) -> "LearnedAimPolicy":
        p = cls()
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            belief, confidence = np.array(data["belief"], float), np.array(data["confidence"], float)
            if belief.shape == confidence.shape == (cls.KNOTS,):
                p.belief, p.confidence = belief, confidence
                p.balls = int(data.get("balls", 0))
                p.scores = {str(k): float(v) for k, v in data.get("scores", {}).items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        return p
