"""
arcade.py - the cat's little arcade (roadmap 2.8 / 2.9), without pygame.

Two modes on the built-in block game (Pong with levels, see minigames/blocks.py):
  * "cat"  ("Watch me play")  the cat plays and learns from every ball: hits
           reward it, misses show it where the ball really went.
  * "you"  ("Teach me")       you play with the arrow keys. The cat learns from
           watching your balls too, and at game over it learns your style.

After 3 taught games it can also play like you. It keeps whichever style earns
more points, so your lessons are a head start and never a ceiling.

The session only produces events ("hit", "miss", "record", "game_over"...);
game.py turns them into speech, poses and memories.
"""

from __future__ import annotations

import random
from typing import List, Optional

try:
    from .minigames.blocks import Blocks
    from .screen_agent.policy import ImitationPolicy, LearnedAimPolicy, steer
    from .screen_agent.state import Observation, StateTracker
except ImportError:  # running from src/
    from minigames.blocks import Blocks
    from screen_agent.policy import ImitationPolicy, LearnedAimPolicy, steer
    from screen_agent.state import Observation, StateTracker

LIVES = 3
GAMES_TO_LEARN = 3        # recorded games before "plays like you" kicks in


EXPLORE = 0.2             # how often it tries the style that isn't its best


def hit_joy(hit_number: int) -> float:
    """Happiness for each hit: the first ones feel best. Misses never take any away."""
    return 2.0 if hit_number <= 5 else 0.5


BLOCK_JOY = 0.3
LEVEL_JOY = 5.0
# What catching a prize does for the cat: need -> change
PRIZE_EFFECTS = {"fish": {"hunger": -5}, "heart": {"happiness": 4}, "yarn": {"energy": 4}}


def choose_style(scores: dict, can_imitate: bool, rng: random.Random) -> str:
    """'own' or 'yours': try both, then mostly the one that earned more points."""
    if not can_imitate:
        return "own"
    for style in ("yours", "own"):
        if style not in scores:
            return style
    best, other = ("own", "yours") if scores["own"] >= scores["yours"] else ("yours", "own")
    return other if rng.random() < EXPLORE else best


def practice(learner: LearnedAimPolicy, games: int, seed: int = 0):
    """Play some games in its head (cats that practiced before this kind of learning existed)."""
    for i in range(games):
        session = ArcadeSession("cat", learner=learner, seed=seed + i)
        while not session.over and session.time < 120:
            session.step(1 / 60)


class ArcadeSession:
    def __init__(self, mode: str, learner: Optional[LearnedAimPolicy] = None, imitation: Optional[ImitationPolicy] = None,
                 best_ever: int = 0, level: int = 1, rng: Optional[random.Random] = None, seed: Optional[int] = None):
        assert mode in ("cat", "you")
        self.mode = mode
        self.rng = rng or random.Random(seed)
        self.pong = Blocks(seed=self.rng.randrange(1 << 30), level=level)
        self.tracker = StateTracker()
        self.imitation = imitation
        self.best_ever = best_ever
        self.over = False
        self.time = 0.0
        self.new_record = False
        self.style = "own"
        self.learner = learner or LearnedAimPolicy()
        self.learner.rng = self.rng
        self.learner.new_ball()
        self.policy = None
        if mode == "cat":
            can_imitate = imitation is not None and imitation.trained and imitation.games_recorded >= GAMES_TO_LEARN
            self.style = choose_style(self.learner.scores, can_imitate, self.rng)
            self.policy = imitation if self.style == "yours" else self.learner
        self.last_action = 0

    @property
    def lives(self) -> int:
        return max(0, LIVES - self.pong.misses)

    def _tracked(self):
        st = self.pong.state()
        ball = None if st["serving"] else (st["ball_x"], st["ball_y"])
        obs = Observation(ball, st["paddle_x"], st["width"], st["height"], st["paddle_y"],
                          st["paddle_w"], st["ball"])
        return obs

    def _cat_action(self, s) -> int:
        """The ball comes first; while it flies away there is time to fetch a prize."""
        if s.visible and s.vy < 0 and self.pong.falling:
            prize = max(self.pong.falling, key=lambda f: f[2])
            return steer(prize[1], s.paddle_x, 8)
        return self.policy.act(s)

    def step(self, dt: float, player_action: int = 0) -> List[str]:
        if self.over:
            return []
        self.time += dt
        s = self.tracker.update(self._tracked(), dt)
        if self.mode == "cat":
            action = self._cat_action(s) if s is not None else 0
        else:
            action = player_action
            if s is not None and self.imitation is not None:
                self.imitation.record(s, action)
        self.last_action = action
        if s is not None:
            self.learner.watch(s)
        p, before = self.pong, self.pong.state()
        events = [e for e in p.step(dt, action) if e != "wall"]
        if "block" in events:
            self.learner.new_ball()     # it bounced off a block: what it saw before says nothing about the landing
        # The moment of truth: the ball reached the paddle line, returned or not
        r = before["ball"] / 2
        line = before["paddle_y"] - r
        if "hit" in events or (not before["serving"] and before["ball_y"] <= line < p.ball_y):
            self.learner.learn((p.ball_x - r) / (before["width"] - 2 * r), 1.0 if "hit" in events else -1.0)
        if "hit" in events and self.pong.rally > self.best_ever and self.pong.rally >= 3 and not self.new_record:
            self.new_record = True
            events.append("record")
        if self.pong.misses >= LIVES:
            self.over = True
            events.append("game_over")
            if self.mode == "cat":
                points = p.hits + p.blocks_hit
                old = self.learner.scores.get(self.style, points)
                self.learner.scores[self.style] = round(0.6 * old + 0.4 * points, 2)
            if self.mode == "you" and self.imitation is not None:
                self.imitation.games_recorded += 1
                self.imitation.train()
                events.append("learned")
        return events

    def summary(self) -> dict:
        p = self.pong
        return {"mode": self.mode, "hits": p.hits, "level": p.level, "blocks": p.blocks_hit,
                "prizes": p.prizes_caught, "misses": p.misses, "best_rally": p.best_rally,
                "hit_rate": round(p.hit_rate(), 2), "style": self.style,
                "seconds": round(self.time, 1), "new_record": self.new_record}

    def reward(self) -> float:
        """How the game felt (-1..1): rallies feel great, losing quickly feels meh (never awful)."""
        return max(-0.3, min(1.0, (self.pong.hits - 2) / 8.0))
