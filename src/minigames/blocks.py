"""
blocks.py - the cat's arcade game: Pong plus blocks to knock down.

Every level is the same game with the blocks in a different shape (wall,
pyramid, heart, fish...). Some blocks drop a prize; clearing them all opens the
next level. After the last shape they start over.

No pygame in the logic, like pong.py. Play it with the arrow keys:
    python src/minigames/blocks.py
"""

from __future__ import annotations

import math
import random
from typing import Dict, List, Optional, Tuple

try:
    from .pong import BALL, COLORS, H, PADDLE_H, PADDLE_SPEED, PADDLE_W, PADDLE_Y, W, Pong
except ImportError:  # running from src/ or standalone
    try:
        from minigames.pong import BALL, COLORS, H, PADDLE_H, PADDLE_SPEED, PADDLE_W, PADDLE_Y, W, Pong
    except ImportError:
        from pong import BALL, COLORS, H, PADDLE_H, PADDLE_SPEED, PADDLE_W, PADDLE_Y, W, Pong

COLS = 11
BLOCK_W, BLOCK_H, GAP = 24, 9, 2
LEFT = (W - COLS * (BLOCK_W + GAP) + GAP) / 2
TOP = 32
SPEED_START, SPEED_MAX, SPEED_UP = 190.0, 300.0, 1.02   # gentler than Pong: the ball comes back sooner
MIN_ANGLE = math.radians(8)      # never straight up: it would bounce in the same column forever
PRIZE_SPEED = 70.0
PRIZES_PER_LEVEL = 4
PRIZES = ("fish", "heart", "yarn")

# The only thing that changes between levels. '#' is a block.
LEVELS: List[Tuple[str, Tuple[str, ...]]] = [
    ("wall", (".#########.",
              ".#########.",
              ".#########.")),
    ("pyramid", (".....#.....",
                 "....###....",
                 "...#####...",
                 "..#######..",
                 ".#########.")),
    ("heart", ("..##...##..",
               ".####.####.",
               ".#########.",
               "..#######..",
               "....###....",
               ".....#.....")),
    ("checkers", ("#.#.#.#.#.#",
                  ".#.#.#.#.#.",
                  "#.#.#.#.#.#",
                  ".#.#.#.#.#.",
                  "#.#.#.#.#.#")),
    ("fish", ("...####...#",
              "..######.##",
              ".##.#######",
              "..######.##",
              "...####...#")),
    ("diamond", (".....#.....",
                 "...#####...",
                 ".####.####.",
                 "...#####...",
                 ".....#.....")),
    ("paw", ("..##...##..",
             "#.##...##.#",
             "#...###...#",
             "...#####...",
             "..#######..",
             "...##.##...")),
    ("cat", (".#.......#.",
             ".##.....##.",
             ".#########.",
             ".##.###.##.",
             ".####.####.",
             "..#######..")),
]

ROW_COLORS = [(240, 120, 140), (245, 160, 100), (250, 210, 90), (140, 205, 140), (120, 180, 235), (170, 150, 230)]
PRIZE_ART = {
    "fish": ((120, 200, 235), ("..###..#", ".#####.#", "########", ".#####.#", "..###..#")),
    "heart": ((240, 90, 120), (".##.##.", "#######", "#######", ".#####.", "..###..", "...#...")),
    "yarn": ((200, 130, 225), ("..###..", ".#.###.", "##.#.##", "###.###", "##.#.##", ".###.#.", "..###..")),
}


class Blocks(Pong):
    """Pong's paddle and ball, with levels. `events` also has "block", "prize", "catch:<kind>" and "level"."""

    def __init__(self, seed: Optional[int] = None, level: int = 1):
        self.level = max(1, int(level))
        self.blocks_hit = 0
        self.prizes_caught = 0
        self.blocks: Dict[Tuple[int, int], Optional[str]] = {}   # (row, col) -> hidden prize or None
        self.falling: List[list] = []                            # [kind, x, y]
        super().__init__(seed)
        self.load_level()

    @property
    def shape(self) -> str:
        return LEVELS[(self.level - 1) % len(LEVELS)][0]

    def load_level(self):
        rows = LEVELS[(self.level - 1) % len(LEVELS)][1]
        self.blocks = {(r, c): None for r, row in enumerate(rows) for c, cell in enumerate(row) if cell == "#"}
        for cell in self.rng.sample(sorted(self.blocks), min(PRIZES_PER_LEVEL, len(self.blocks))):
            self.blocks[cell] = self.rng.choice(PRIZES)
        self.falling = []

    @staticmethod
    def block_rect(cell: Tuple[int, int]) -> Tuple[float, float, float, float]:
        x, y = LEFT + cell[1] * (BLOCK_W + GAP), TOP + cell[0] * (BLOCK_H + GAP)
        return x, y, x + BLOCK_W, y + BLOCK_H

    def _launch(self, angle: float):
        if abs(angle) < MIN_ANGLE:
            angle = math.copysign(MIN_ANGLE, angle or self.rng.choice((-1, 1))) * self.rng.uniform(1, 2)
        self.vx, self.vy = self.speed * math.sin(angle), -self.speed * math.cos(angle)

    def serve(self):
        """The ball leaves from the paddle, upwards."""
        self.ball_x, self.ball_y = self.paddle_x, PADDLE_Y - BALL / 2 - 1.0
        self.speed = SPEED_START
        self._launch(math.radians(self.rng.uniform(15, 45)) * self.rng.choice((-1, 1)))
        self.rally = 0
        self.serve_delay = 0.6

    def step(self, dt: float, action: int) -> List[str]:
        events: List[str] = []
        self.t += dt
        self.paddle_x += max(-1, min(1, int(action))) * PADDLE_SPEED * dt
        self.paddle_x = min(max(self.paddle_x, PADDLE_W / 2), W - PADDLE_W / 2)
        self._step_prizes(dt, events)
        if self.serve_delay > 0:
            self.serve_delay -= dt
            self.ball_x = self.paddle_x
            return events

        r = BALL / 2
        prev_x, prev_y = self.ball_x, self.ball_y
        self.ball_x += self.vx * dt
        self.ball_y += self.vy * dt
        if self.ball_x < r:
            self.ball_x, self.vx = 2 * r - self.ball_x, abs(self.vx)
            events.append("wall")
        elif self.ball_x > W - r:
            self.ball_x, self.vx = 2 * (W - r) - self.ball_x, -abs(self.vx)
            events.append("wall")
        if self.ball_y < r:
            self.ball_y, self.vy = 2 * r - self.ball_y, abs(self.vy)
            events.append("wall")

        self._hit_block(prev_x, prev_y, events)
        if not self.blocks:
            self.level += 1
            self.load_level()
            rally = self.rally
            self.serve()
            self.rally = rally               # clearing a level doesn't break the rally
            self.serve_delay = 1.2
            events.append("level")
            return events

        line = PADDLE_Y - r
        if self.vy > 0 and prev_y <= line <= self.ball_y:
            off = self.ball_x - self.paddle_x
            if abs(off) <= PADDLE_W / 2 + r:
                self.ball_y = line - (self.ball_y - line)
                self.speed = min(SPEED_MAX, self.speed * SPEED_UP)
                self._launch(max(-1.0, min(1.0, off / (PADDLE_W / 2))) * math.radians(55))
                self.hits += 1
                self.rally += 1
                self.best_rally = max(self.best_rally, self.rally)
                events.append("hit")
        if self.ball_y > H + BALL:
            self.misses += 1
            events.append("miss")
            self.serve()
        return events

    def _hit_block(self, prev_x, prev_y, events):
        r = BALL / 2
        touching = []
        for cell in self.blocks:
            x1, y1, x2, y2 = self.block_rect(cell)
            if x1 - r < self.ball_x < x2 + r and y1 - r < self.ball_y < y2 + r:
                touching.append((abs((x1 + x2) / 2 - self.ball_x), cell))
        if not touching:
            return
        cell = min(touching)[1]
        x1, y1, x2, y2 = self.block_rect(cell)
        if y1 - r < prev_y < y2 + r:         # it was already level with the block: side hit
            self.vx = math.copysign(self.vx, prev_x - (x1 + x2) / 2)
        else:
            self.vy = math.copysign(self.vy, prev_y - (y1 + y2) / 2)
        self.ball_x, self.ball_y = prev_x, prev_y
        prize = self.blocks.pop(cell)
        self.blocks_hit += 1
        events.append("block")
        if prize:
            self.falling.append([prize, (x1 + x2) / 2, y2])
            events.append("prize")

    def _step_prizes(self, dt, events):
        for prize in list(self.falling):
            prize[2] += PRIZE_SPEED * dt
            if PADDLE_Y - 4 <= prize[2] <= PADDLE_Y + PADDLE_H + 4 and abs(prize[1] - self.paddle_x) <= PADDLE_W / 2 + 4:
                self.falling.remove(prize)
                self.prizes_caught += 1
                events.append(f"catch:{prize[0]}")
            elif prize[2] > H + 8:
                self.falling.remove(prize)   # it got away: nothing lost

    # ----------------------------------------------------------------- render
    def render(self, surface, rect=None, font=None):
        import pygame
        if rect is None:
            rect = surface.get_rect()
        board = pygame.Surface((W, H))
        board.fill(COLORS["bg"])
        pygame.draw.rect(board, COLORS["wall"], (0, 0, W, H), 3)
        if font is not None:
            for text, where in ((f"level {self.level}", {"topleft": (9, 8)}), (f"{self.rally}", {"topright": (W - 9, 8)})):
                txt = font.render(text, True, COLORS["text"])
                board.blit(txt, txt.get_rect(**where))
        for cell, prize in self.blocks.items():
            x1, y1, _x2, _y2 = self.block_rect(cell)
            box = pygame.Rect(int(x1), int(y1), BLOCK_W, BLOCK_H)
            pygame.draw.rect(board, ROW_COLORS[cell[0] % len(ROW_COLORS)], box, border_radius=2)
            if prize:                        # a light dot: something is inside
                pygame.draw.rect(board, (255, 250, 244), (box.centerx - 2, box.centery - 2, 4, 4))
        for kind, x, y in self.falling:
            color, art = PRIZE_ART[kind]
            for j, line in enumerate(art):
                for i, dot in enumerate(line):
                    if dot == "#":
                        board.fill(color, (int(x) - len(line) + i * 2, int(y) - len(art) + j * 2, 2, 2))
        pygame.draw.rect(board, COLORS["paddle"],
                         (int(self.paddle_x - PADDLE_W / 2), PADDLE_Y, PADDLE_W, PADDLE_H), border_radius=3)
        if self.serve_delay <= 0 or int(self.serve_delay * 8) % 2 == 0:
            pygame.draw.rect(board, COLORS["ball"],
                             (int(self.ball_x - BALL / 2), int(self.ball_y - BALL / 2), BALL, BALL))
        if rect.size != (W, H):
            board = pygame.transform.scale(board, rect.size)
        surface.blit(board, rect.topleft)


def main():  # pragma: no cover - interactive
    import pygame
    pygame.init()
    screen = pygame.display.set_mode((W * 2, H * 2))
    pygame.display.set_caption("LittleCat Blocks")
    font, clock, game = pygame.font.Font(None, 20), pygame.time.Clock(), Blocks()
    while not any(e.type == pygame.QUIT or (e.type == pygame.KEYDOWN and e.key == pygame.K_ESCAPE)
                  for e in pygame.event.get()):
        keys = pygame.key.get_pressed()
        game.step(1 / 60, (1 if keys[pygame.K_RIGHT] else 0) - (1 if keys[pygame.K_LEFT] else 0))
        game.render(screen, font=font)
        pygame.display.flip()
        clock.tick(60)
    pygame.quit()


if __name__ == "__main__":
    main()
