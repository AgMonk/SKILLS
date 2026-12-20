#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""《少女前线》研发 -> 装备强化 -> 强化 5 星装备 自动操作脚本。

全局素材消耗优先级：四星 +9/+10 -> 四星 PEQ-15 -> 三星 + 二星。
分三个阶段执行：
  1. 第一阶段：只用四星 +9/+10 强化低于 +9 的五星，尽量把五星推到 +9；
     目标达到 +9 即结束本轮，继续下一个低于 +9 的五星，直到耗尽第一种素材。
  2. 第二阶段：只用四星 PEQ-15（不限等级）强化 +9 的五星到 +10；
     直到 PEQ-15 耗尽，或没有 +9 五星目标。
  3. 第三阶段：用后两种素材（剩余 PEQ-15 优先，其次三星 + 二星）强化
     +9 或未达 +9 的五星；仍优先处理低于 +9 的五星，达到 +9 即换下一个目标。

脚本只操作鼠标和窗口，不读取或修改游戏数据。默认运行 1 轮；--dry-run 只检查不强化。
"""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image

import equipment_ui_base as b


APP_DIR = Path(__file__).resolve().parent
ASSET_DIR = APP_DIR / "assets"
STATE_DIR = APP_DIR / "state"
EVIDENCE_DIR = APP_DIR / "evidence"
PROGRESS_FILE = STATE_DIR / "progress.json"


# 筛选面板：星级按钮中心（1280x720 基准）
STAR_CELLS: dict[int, tuple[int, int]] = {
    5: (617, 177),
    4: (766, 177),
    3: (978, 177),
    2: (617, 247),
}

# 强化主界面左侧目标卡片固定位置（1280x720）
ENH_TARGET_X = 238
ENH_TARGET_Y = 260

# 等级角标字形区域（卡片局部坐标，x0,y0,x1,y1）
GLYPH_PATCH = (130, 130, 164, 148)

# 角标模板；脚本生成/维护 assets/level_plus{N}.png（0 无角标；1/4 暂无模板，不影响只判断 +9/+10）
LEVEL_TEMPLATE_LEVELS = (2, 3, 5, 6, 7, 8, 9, 10)

# 四星 PEQ-15：全局素材优先级第二（仅次于四星 +9/+10，高于二/三星）
PEQ_NAME_DX, PEQ_NAME_DY = 6, 155
PEQ_NAME_W, PEQ_NAME_H = 146, 31
PEQ_NAME_THRESHOLD = 0.75

MAX_TARGET_SCROLL_STEPS = 200
MAX_MATERIAL_SCROLL_STEPS = 400


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


# ---------------------------------------------------------------------------
# 卡片检测与等级识别
# ---------------------------------------------------------------------------


@dataclass
class CardHit:
    col: int
    x: int
    top: int

    @property
    def center(self) -> tuple[int, int]:
        return self.x + b.CARD_W // 2, self.top + 110


@dataclass
class TargetChoice:
    card: CardHit
    level: int
    score: float


def card_crop(img: np.ndarray, card: CardHit) -> np.ndarray:
    return img[card.top : card.top + b.CARD_H, card.x : card.x + b.CARD_W]


def _border_strong(arr: np.ndarray, x: int, y: int) -> bool:
    """检测卡片横向亮边框（适用于任意滚动位置和目标/素材列表）。"""
    if y < 0 or y >= arr.shape[0] or x + 156 >= arr.shape[1]:
        return False
    row = arr[y, x + 8 : x + 156]
    brightness = row.mean(axis=1)
    sat = row.max(axis=1) - row.min(axis=1)
    gray_frac = float(((brightness > 110) & (sat < 50)).mean())
    return gray_frac >= 0.75 and float(brightness.mean()) >= 150.0


def scan_cards_by_border(img: np.ndarray) -> list[CardHit]:
    """扫描当前画面所有完整可见的卡片（不依赖星级/名称，仅靠上下边框配对）。"""
    arr = img.astype(np.float32)
    hits: list[CardHit] = []
    for col, x in enumerate(b.CARD_XS):
        ys = [y for y in range(100, 423) if _border_strong(arr, x, y)]
        groups: list[tuple[int, int]] = []
        start: Optional[int] = None
        prev: Optional[int] = None
        for y in ys + [None]:
            if y is not None and (start is None or y == prev + 1):
                if start is None:
                    start = y
                prev = y
            else:
                if start is not None and prev is not None:
                    groups.append((start, prev))
                start, prev = y, y
        for top, bottom in groups:
            if bottom - top > 4:
                continue
            # 顶部亮线 + 约 289px 后的底部亮线，配对为同一张完整卡片
            if any(_border_strong(arr, x, by) for by in range(top + 286, top + 294)):
                hits.append(CardHit(col=col, x=x, top=top))
    hits.sort(key=lambda c: (c.top, c.col))
    return hits


def _load_level_templates() -> dict[int, np.ndarray]:
    templates: dict[int, np.ndarray] = {}
    for lv in LEVEL_TEMPLATE_LEVELS:
        path = ASSET_DIR / f"level_plus{lv}.png"
        if not path.exists():
            raise RuntimeError(f"缺少等级模板：{path}")
        templates[lv] = np.asarray(Image.open(path).convert("L")) > 0
    return templates


LEVEL_TEMPLATES = _load_level_templates()
PEQ_NAME_TEMPLATE = np.asarray(
    Image.open(ASSET_DIR / "peq15_name.png").convert("L"), dtype=np.float32
)


def _rgb_gray(arr: np.ndarray) -> np.ndarray:
    a = arr.astype(np.float32)
    return a[..., 0] * 0.299 + a[..., 1] * 0.587 + a[..., 2] * 0.114


def _ncc(a: np.ndarray, b: np.ndarray) -> float:
    a = a - a.mean()
    b = b - b.mean()
    denom = float(np.sqrt((a * a).sum() * (b * b).sum()))
    if denom <= 0:
        return 0.0
    return float((a * b).sum() / denom)


def is_peq15(card_rgb: np.ndarray) -> bool:
    """识别四星卡名称是否为 PEQ-15（名称区域灰度模板 NCC）。"""
    if card_rgb.shape[0] < PEQ_NAME_DY + PEQ_NAME_H or card_rgb.shape[1] < PEQ_NAME_DX + PEQ_NAME_W:
        return False
    patch = _rgb_gray(
        card_rgb[
            PEQ_NAME_DY : PEQ_NAME_DY + PEQ_NAME_H,
            PEQ_NAME_DX : PEQ_NAME_DX + PEQ_NAME_W,
        ]
    )
    if patch.shape != PEQ_NAME_TEMPLATE.shape:
        return False
    return _ncc(patch, PEQ_NAME_TEMPLATE) >= PEQ_NAME_THRESHOLD


def glyph_mask(card_rgb: np.ndarray) -> np.ndarray:
    """提取卡片右下角青色等级角标里的白色字形（屏蔽卡面白色干扰）。"""
    arr = card_rgb.astype(np.int16)
    r, g, bl = arr[..., 0], arr[..., 1], arr[..., 2]
    white = (r > 150) & (g > 150) & (bl > 140)
    yy, xx = np.indices(white.shape)
    # 青色三角角标几何范围：右下角，斜边以上卡面白色排除
    tri = (xx <= 163) & (yy >= 112) & ((xx + yy) >= 270)
    teal = (g > 95) & (bl > 80) & (r < 120) & ((g - r) > 35)
    near = teal.copy()
    for dy in range(-2, 3):
        for dx in range(-2, 3):
            near |= np.roll(np.roll(teal, dy, 0), dx, 1)
    mask = white & tri & near
    x0, y0, x1, y1 = GLYPH_PATCH
    return mask[y0:y1, x0:x1]


def _mask_iou(a: np.ndarray, c: np.ndarray) -> float:
    union = int((a | c).sum())
    if union <= 0:
        return 0.0
    return float((a & c).sum()) / union


def _glyph_similarity(template: np.ndarray, mask: np.ndarray) -> float:
    best = 0.0
    for dy in range(-1, 2):
        for dx in range(-1, 2):
            shifted = np.roll(np.roll(template, dy, 0), dx, 1)
            best = max(best, _mask_iou(shifted, mask))
    return best


def classify_level(card_rgb: np.ndarray) -> tuple[int, float]:
    """识别卡片强化等级。

    返回 (level, score)：有角标时用最近邻模板返回最匹配等级，无角标返回 0。
    对关键等级加严：+9 需匹配度 >=0.72 且领先次优 >=0.04，+10 需 >=0.68，
    避免库存里暂无模板的 +4 等字形被误判成 +9，从而错误切换素材阶段。
    """
    mask = glyph_mask(card_rgb) > 0
    if int(mask.sum()) < 20:
        return 0, 0.0
    scores = sorted(
        ((_glyph_similarity(tpl, mask), lv) for lv, tpl in LEVEL_TEMPLATES.items()),
        reverse=True,
    )
    best_score, best_lv = scores[0]
    second_score = scores[1][0] if len(scores) > 1 else 0.0
    if best_score < 0.58:
        return 0, best_score
    if best_lv == 9 and (best_score < 0.72 or best_score - second_score < 0.01):
        return 0, best_score
    if best_lv == 10 and best_score < 0.68:
        return 0, best_score
    return best_lv, best_score


def level_desc(level: int) -> str:
    if level in (9, 10):
        return f"+{level}"
    if level == 0:
        return "低于+9（无角标/+0或未识别）"
    return f"低于+9（约+{level}）"


# ---------------------------------------------------------------------------
# 列表与筛选
# ---------------------------------------------------------------------------


def list_region_diff(a: np.ndarray, c: np.ndarray) -> float:
    x0, y0, x1, y1 = b.LIST_AREA
    aa = a[y0:y1, x0:x1].astype(np.float32)
    cc = c[y0:y1, x0:x1].astype(np.float32)
    return float(np.mean(np.abs(aa - cc)))


def scroll_list_to_top(ui: b.GameUI, desc: str) -> np.ndarray:
    img = ui.wait_for_stable_cards(2.5, desc)
    for _ in range(12):
        before = img
        ui._wheel_material_list(up=True, notches=b.SCROLL_TOP_NOTCHES)
        # 大格数滚轮动画可能晚于第一帧才开始；直接等待稳定会把滚动前的画面
        # 误判为“已到顶部”，导致后续从半截位置扫描漏掉上面的候选。
        time.sleep(0.6)
        img = ui.wait_for_stable_cards(3.0, desc)
        if list_region_diff(before, img) < 0.5:
            # 没看到位移时再确认一次，防止滚动动画迟到导致误判已回顶。
            time.sleep(0.6)
            img2 = ui.wait_for_stable_cards(3.0, desc)
            if list_region_diff(before, img2) < 0.5:
                return img2
            img = img2
            continue
    raise RuntimeError(f"未能把{desc}滚回顶部。")


def scroll_list_down_once(ui: b.GameUI, before: np.ndarray, desc: str) -> tuple[np.ndarray, bool]:
    ui._wheel_material_list(up=False, notches=b.SCROLL_STEP_NOTCHES)
    time.sleep(0.6)
    img = ui.wait_for_stable_cards(3.5, desc)
    if list_region_diff(before, img) >= 0.5:
        return img, True
    # 滚轮事件偶尔延迟生效；未检测到位移时再等一轮确认是否真的到底。
    time.sleep(0.6)
    img2 = ui.wait_for_stable_cards(3.5, desc)
    return img2, list_region_diff(before, img2) >= 0.5


def _select_star_cell(ui: b.GameUI, page: str, star: int) -> None:
    center = STAR_CELLS[star]
    for attempt in range(1, 4):
        img = ui.capture()
        if b.filter_cell_selected(img, center):
            return
        ui.click(*center)
        time.sleep(0.55)
        img = ui.capture()
        if not ui.is_filter_panel(img):
            raise RuntimeError("点击星级后筛选框意外关闭。")
        if b.filter_cell_selected(img, center):
            if ui.verbose:
                extra = f"（第 {attempt} 次点击生效）" if attempt > 1 else ""
                log(f"{page} 页：已选中“{star}星”{extra}")
            return
        time.sleep(0.35)
        if ui.verbose:
            log(f"{page} 页：点击“{star}星”后未识别到选中状态，重试（{attempt}/3）")
    raise RuntimeError(f"点击“{star}星”后未能识别到选中状态。")


def apply_star_filter(ui: b.GameUI, page: str, stars: list[int]) -> np.ndarray:
    """重置筛选后勾选指定星级（可多选），确认应用并等待列表稳定。"""
    # 1) 打开面板并回顶部，重置所有条件（重置后面板自动关闭）
    ui._open_filter_panel(page, scroll_to_top=True)
    ui.click(*b.FILTER_RESET_BTN)
    time.sleep(0.8)
    img = ui.capture()
    if ui.is_filter_panel(img):
        time.sleep(0.8)
        img = ui.capture()
        if ui.is_filter_panel(img):
            raise RuntimeError(f"{page} 页筛选重置后筛选框未关闭。")

    # 2) 重新打开面板并回顶部，勾选星级
    ui._open_filter_panel(page, scroll_to_top=True)
    for star in stars:
        _select_star_cell(ui, page, star)

    # 3) 应用前复核所有星级均为选中
    img = ui.capture()
    if not ui.is_filter_panel(img):
        raise RuntimeError(f"{page} 页星级筛选框意外关闭。")
    for star in stars:
        if not b.filter_cell_selected(img, STAR_CELLS[star]):
            raise RuntimeError(f"{page} 页选择星级“{star}星”后选中状态丢失。")
    if ui.verbose:
        log(f"{page} 页：星级筛选 = " + " + ".join(f"{s}星" for s in stars))

    # 4) 确认并等待筛选后的列表稳定
    ui.click(*b.FILTER_CONFIRM_BTN)
    closed = False
    for _ in range(12):
        time.sleep(0.25)
        img = ui.capture()
        if not ui.is_filter_panel(img):
            closed = True
            break
    if not closed:
        raise RuntimeError(f"{page} 页筛选框未能关闭。")
    label = " + ".join(f"{s}星" for s in stars)
    return ui.wait_for_stable_cards(4.0, f"{page} {label}筛选后的卡片列表")


def ensure_target_filter(ui: b.GameUI, filters: dict, stars: tuple[int, ...] = (5,)) -> np.ndarray:
    if filters.get("target_stars") != stars:
        img = apply_star_filter(ui, "target", list(stars))
        filters["target_stars"] = stars
        return img
    return ui.wait_for_stable_cards(2.5, "目标装备卡片列表")


def ensure_material_filter(
    ui: b.GameUI, filters: dict, mode: str
) -> tuple[np.ndarray, bool]:
    """确保素材页星级筛选与模式一致。返回 (当前画面, 是否刚应用了筛选)。"""
    stars = {"high4": (4,), "peq4": (4,), "low23": (3, 2)}[mode]
    if filters.get("material_stars") != stars:
        img = apply_star_filter(ui, "material", list(stars))
        filters["material_stars"] = stars
        return img, True
    return ui.wait_for_stable_cards(2.5, "素材列表"), False


# ---------------------------------------------------------------------------
# 目标搜索
# ---------------------------------------------------------------------------


# 列表角标偶发误读的目标卡（列表看起来低于+9，点进去实测+9/+10）。
# 记住其角标二值图形，后续轮次再次扫到同一外观时直接跳过，避免每轮重复点开复核。
_KNOWN_MISREAD_TARGET_GLYPHS: list[np.ndarray] = []


def _target_name_signature(img: np.ndarray, card: CardHit) -> np.ndarray:
    crop = card_crop(img, card)
    # 名称文字条带在卡内位置固定；用于在同一轮扫描中记住已实测不符的卡。
    return _rgb_gray(crop[155:186, 6:152])


def _choose_target_card(
    ui: b.GameUI, img: np.ndarray, card: CardHit, lv: int, sc: float
) -> TargetChoice:
    log(
        f"选择 5星目标：第{card.col + 1}列，顶部 y≈{card.top}，"
        f"识别等级 {level_desc(lv)}（匹配度 {sc:.2f}）"
    )
    ui.click(*card.center)
    enh = ui.wait_for(ui.is_enhancement, 5.0, "选择 5星目标后的装备强化界面")
    if ui.is_max_level(enh):
        actual_lv, actual_sc = 10, 1.0
    else:
        actual_lv, actual_sc = read_enhancement_target_level(enh)
    if actual_lv != lv:
        log(
            f"目标等级复核：列表识别 {level_desc(lv)}（{sc:.2f}），"
            f"强化页实测 {level_desc(actual_lv)}（{actual_sc:.2f}），以强化页实测为准。"
        )
    return TargetChoice(card=card, level=actual_lv, score=actual_sc)


def find_five_star_target(
    ui: b.GameUI, filters: dict, want: str = "auto"
) -> Optional[TargetChoice]:
    """按阶段选择五星目标。

    want:
      below - 只选择低于 +9 的五星（第一阶段）；
      nine  - 只选择 +9 的五星（第二阶段）；
      auto  - 优先低于 +9，没有时再选 +9（第三阶段）。
    """
    if want not in ("below", "nine", "auto"):
        raise ValueError(f"未知目标偏好：{want}")
    rejected_sigs: list[np.ndarray] = []
    verified_nine_sigs: list[np.ndarray] = []

    def is_rejected(img: np.ndarray, card: CardHit) -> bool:
        crop = card_crop(img, card)
        sig = _target_name_signature(img, card)
        if any(
            float(np.mean(np.abs(sig.astype(np.float32) - old.astype(np.float32)))) < 1.5
            for old in rejected_sigs
        ):
            return True
        gm = glyph_mask(crop)
        return any(
            float(np.mean(gm != old)) < 0.03 for old in _KNOWN_MISREAD_TARGET_GLYPHS
        )

    def is_verified_nine(img: np.ndarray, card: CardHit) -> bool:
        sig = _target_name_signature(img, card)
        return any(
            float(np.mean(np.abs(sig.astype(np.float32) - old.astype(np.float32)))) < 1.5
            for old in verified_nine_sigs
        )

    def remember_rejected(img: np.ndarray, card: CardHit, cache_global: bool = False) -> None:
        rejected_sigs.append(_target_name_signature(img, card).copy())
        if cache_global:
            gm = glyph_mask(card_crop(img, card)).copy()
            if not any(float(np.mean(gm != old)) < 0.03 for old in _KNOWN_MISREAD_TARGET_GLYPHS):
                _KNOWN_MISREAD_TARGET_GLYPHS.append(gm)

    while len(rejected_sigs) < 50:
        img = ui.open_target_selection()
        ensure_target_filter(ui, filters)
        img = scroll_list_to_top(ui, "目标装备卡片列表")
        restart_scan = False
        saw_nine = False
        for step in range(MAX_TARGET_SCROLL_STEPS + 1):
            cards = scan_cards_by_border(img)
            if ui.verbose and (step == 0 or step % 10 == 0):
                log(f"5星目标页扫描：第 {step + 1} 屏，当前完整可见卡片 {len(cards)} 张")
            for card in cards:
                if is_rejected(img, card):
                    continue
                lv, sc = classify_level(card_crop(img, card))
                if lv == 10:
                    if ui.verbose:
                        log(f"跳过 5星+10：第{card.col + 1}列，顶部 y≈{card.top}")
                    continue
                if lv == 9:
                    if want == "nine":
                        choice = _choose_target_card(ui, img, card, lv, sc)
                        if choice.level == 9:
                            return choice
                        remember_rejected(img, card, cache_global=True)
                        restart_scan = True
                        break
                    saw_nine = True
                    if ui.verbose:
                        log(
                            f"记录 5星+9 候选：第{card.col + 1}列，顶部 y≈{card.top}；"
                            "继续向后寻找低于 +9 的五星目标"
                        )
                    continue
                # 低于 +9
                if want == "nine":
                    if ui.verbose:
                        log(f"跳过低于+9的五星：第{card.col + 1}列，顶部 y≈{card.top}")
                    continue
                # 第一阶段/第三阶段：优先选它；但点击后用强化页复核实际等级
                sig = _target_name_signature(img, card).copy()
                choice = _choose_target_card(ui, img, card, lv, sc)
                if choice.level == 10 or choice.level >= 9:
                    if want == "auto" and choice.level == 9:
                        log(
                            "该卡列表误读为低于 +9，实测为 +9；第三阶段仍优先寻找真正"
                            "低于 +9 的目标，先记录该 +9 目标作为兜底候选。"
                        )
                        verified_nine_sigs.append(sig)
                    else:
                        log(
                            f"该卡列表识别为 {level_desc(lv)}，但强化页实测 "
                            f"{level_desc(choice.level)}，不符合当前目标偏好；跳过并继续扫描。"
                        )
                    remember_rejected(img, card, cache_global=True)
                    restart_scan = True
                    break
                return choice
            if restart_scan:
                break
            if step >= MAX_TARGET_SCROLL_STEPS:
                break
            img, changed = scroll_list_down_once(ui, img, "目标装备卡片列表")
            if not changed:
                break
        if restart_scan:
            continue

        if want in ("below", "nine") or (not saw_nine and not verified_nine_sigs):
            ui.leave_selection()
            return None

        # 第三阶段兜底：没有任何低于 +9 的目标时，回到顶部选择 +9 目标强化到 +10
        log("5星目标页已没有低于 +9 的目标，改为选择 +9 目标强化到 +10。")
        img = scroll_list_to_top(ui, "目标装备卡片列表")
        for step in range(MAX_TARGET_SCROLL_STEPS + 1):
            for card in scan_cards_by_border(img):
                if is_rejected(img, card) and not is_verified_nine(img, card):
                    continue
                lv, sc = classify_level(card_crop(img, card))
                if lv == 9 or is_verified_nine(img, card):
                    choice = _choose_target_card(ui, img, card, lv, sc)
                    if choice.level == 9:
                        return choice
                    remember_rejected(img, card, cache_global=True)
                    restart_scan = True
                    break
            if restart_scan:
                break
            if step >= MAX_TARGET_SCROLL_STEPS:
                break
            img, changed = scroll_list_down_once(ui, img, "目标装备卡片列表")
            if not changed:
                break
        if restart_scan:
            continue
        ui.leave_selection()
        return None

    raise RuntimeError("连续多张候选卡的列表等级与强化页实测等级不一致，已停止。")


# ---------------------------------------------------------------------------
# 素材搜索与选择
# ---------------------------------------------------------------------------


def _pick_candidate(
    img: np.ndarray, tier: str, skip: set[tuple[int, int]]
) -> tuple[Optional[CardHit], int, float, bool]:
    """返回 (卡, 等级, 匹配度, 是否 PEQ-15)。"""
    for card in scan_cards_by_border(img):
        key = (card.col, card.top)
        if key in skip:
            continue
        crop = card_crop(img, card)
        if tier == "low23":
            return card, 0, 0.0, False
        lv, sc = classify_level(crop)
        if tier == "high4":
            if lv in (9, 10):
                return card, lv, sc, False
            continue
        if tier == "peq4":
            if is_peq15(crop):
                return card, lv, sc, True
            continue
        return card, lv, sc, False
    return None, 0, 0.0, False


def _click_material_card(
    ui: b.GameUI, before: np.ndarray, card: CardHit
) -> tuple[bool, np.ndarray, float]:
    """点击素材卡并检查是否真的被选中。返回 (成功, 点击后画面, 列表外侧差异)。"""
    x0, y0 = card.x, card.top
    ui.click(*card.center)
    ui.move_cursor(*b.NEUTRAL_CURSOR)
    time.sleep(0.35)
    after = ui.capture()
    # 选择高等级素材后，游戏会在列表上方弹出“已足够强化至上限”的提示条，
    # 该提示条会遮住右侧“智能选择”模板，导致 is_material_list(after)=False；
    # 这里改由下方“卡内发生变化、其它列表区域保持不变”的差异校验确认选中，
    # 不再仅因提示条遮挡就误判为离开素材页。

    inner_a = before[y0 + 4 : y0 + b.CARD_H - 4, x0 + 4 : x0 + b.CARD_W - 4].astype(np.float32)
    inner_b = after[y0 + 4 : y0 + b.CARD_H - 4, x0 + 4 : x0 + b.CARD_W - 4].astype(np.float32)
    inner_diff = float(np.mean(np.abs(inner_a - inner_b)))

    ax0, ay0, ax1, ay1 = b.LIST_AREA
    diff = np.mean(
        np.abs(
            before[ay0:ay1, ax0:ax1].astype(np.float32)
            - after[ay0:ay1, ax0:ax1].astype(np.float32)
        ),
        axis=2,
    )
    mask = np.ones(diff.shape, dtype=bool)
    px0 = max(0, x0 - 8 - ax0)
    px1 = min(ax1 - ax0, x0 + b.CARD_W + 8 - ax0)
    py0 = max(0, y0 - 8 - ay0)
    py1 = min(ay1 - ay0, y0 + b.CARD_H + 8 - ay0)
    mask[py0:py1, px0:px1] = False
    tx0, ty0, tx1, ty1 = b.TOAST_AVOID_ZONE
    mask[
        max(0, ty0 - ay0) : min(ay1 - ay0, ty1 - ay0),
        max(0, tx0 - ax0) : min(ax1 - ax0, tx1 - ax0),
    ] = False
    outer_diff = float(diff[mask].mean()) if mask.any() else 0.0

    if ui.verbose:
        log(
            f"素材选中校验：卡内差异={inner_diff:.1f}，列表其它区域差异={outer_diff:.2f}"
        )
    if inner_diff >= 8.0 and outer_diff <= 1.0:
        return True, after, outer_diff
    return False, after, outer_diff


def find_and_select_material(
    ui: b.GameUI,
    tier: str,
    from_top: bool,
    dry_run: bool,
) -> tuple[Optional[CardHit], int, float, np.ndarray]:
    """从素材列表向下扫描并选择一张符合 tier 的素材；返回卡、等级、匹配度、画面。

    tier:
      high4 - 四星中只接受 +9 或 +10
      peq4  - 四星中只接受 PEQ-15（不限强化等级）
      low23 - 任意二/三星（列表已由筛选限定）
    dry_run=True 时不点击卡片。
    """
    desc = "素材列表"
    if from_top:
        img = scroll_list_to_top(ui, desc)
    else:
        img = ui.wait_for_stable_cards(2.5, desc)

    # 刚切完筛选或刚打开素材页时，列表可能是动画中的空帧；等到至少出现
    # 一张完整卡片再开始判断，避免把空帧误判成“没有可用素材”。
    for _ in range(5):
        if scan_cards_by_border(img):
            break
        time.sleep(0.7)
        img = ui.wait_for_stable_cards(2.5, desc)

    for step in range(MAX_MATERIAL_SCROLL_STEPS + 1):
        skip: set[tuple[int, int]] = set()
        if ui.verbose and step < 12:
            detail = []
            for c in scan_cards_by_border(img):
                clv = 0 if tier == "low23" else classify_level(card_crop(img, c))[0]
                detail.append(f"{c.col + 1}@{c.top}={clv}")
            log(f"素材列表第 {step} 屏等级：" + (" ".join(detail) or "无完整卡片"))
        while True:
            card, lv, sc, is_peq = _pick_candidate(img, tier, skip)
            if card is None:
                break
            tier_text = {
                "high4": f"四星+{lv}",
                "peq4": "四星PEQ-15",
                "low23": "二/三星",
            }[tier]
            pos_text = f"第{card.col + 1}列，顶部 y≈{card.top}"
            if dry_run:
                log(f"[dry-run] 找到候选素材：{tier_text}，{pos_text}；未点击。")
                return card, lv, sc, img

            ok, after, outer_diff = _click_material_card(ui, img, card)
            if ok:
                log(f"选中素材：{tier_text}，{pos_text}")
                return card, lv, sc, after

            if outer_diff > 1.0:
                # 列表似乎发生了滚动/换位，重新以当前画面为准扫描
                if ui.is_material_list(after):
                    img = ui.wait_for_stable_cards(2.5, desc)
                    continue
                return None, 0, 0.0, after

            log(f"候选素材不可选（可能已锁定/受保护），跳过：{tier_text}，{pos_text}")
            skip.add((card.col, card.top))
            img = after

        if step >= MAX_MATERIAL_SCROLL_STEPS:
            break
        before = img
        img, changed = scroll_list_down_once(ui, before, desc)
        if not changed:
            return None, 0, 0.0, img
        if ui.verbose and ((step + 1) < 12 or (step + 1) % 20 == 0):
            log(
                f"素材列表扫描：第 {step + 1} 步（候选 {tier}，当前完整卡片 "
                f"{len(scan_cards_by_border(img))} 张）。"
            )

    return None, 0, 0.0, img


def search_material(
    ui: b.GameUI,
    mode: str,
    filters: dict,
    first_material: bool,
    dry_run: bool,
) -> tuple[Optional[CardHit], int, float, np.ndarray, str]:
    """根据当前目标阶段搜索素材。返回 (卡, 等级, 匹配度, 画面, 档位说明)。"""
    img, just_filtered = ensure_material_filter(ui, filters, mode)
    # 五星强化跨多个装备名称筛选四星，并不保证下一张高等级四星仍在原位置之后；
    # 每次重新打开素材页都从顶部完整扫描，避免沿用旧滚动位置漏掉上方素材。
    from_top = True

    if mode == "low23":
        card, lv, sc, img2 = find_and_select_material(ui, "low23", from_top, dry_run)
        return card, lv, sc, img2, "二/三星"

    if mode == "peq4":
        # 五星目标 +9 之后：先使用四星 PEQ-15，优先级高于二/三星
        card, lv, sc, img2 = find_and_select_material(ui, "peq4", from_top, dry_run)
        return card, lv, sc, img2, "四星PEQ-15"

    # mode == "high4"：只接受四星 +9/+10，不回退到其他四星（PEQ-15 也不在此阶段使用）
    card, lv, sc, img2 = find_and_select_material(ui, "high4", from_top, dry_run)
    return card, lv, sc, img2, "四星+9/+10"


# ---------------------------------------------------------------------------
# 强化确认流程（复用/收紧自合并同名装备脚本）
# ---------------------------------------------------------------------------


def confirm_reinforcement(ui: b.GameUI) -> np.ndarray:
    """点击素材确定 -> 强化主确定 -> 处理高星/开发值超限等连续弹窗 -> 等动画结束。"""
    ui.click(*b.CLICK_MATERIAL_CONFIRM)
    time.sleep(0.3)
    ui.wait_for(ui.is_enhancement, 5.0, "选择素材后返回强化界面")
    time.sleep(0.65)

    ui.click(*b.CLICK_MAIN_CONFIRM)
    warning_shown = False
    warning_img: Optional[np.ndarray] = None
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        time.sleep(0.25)
        img = ui.capture()
        if ui.is_warning(img):
            warning_shown = True
            warning_img = img
            break
    if warning_shown:
        img, dismissed = ui.dismiss_warning_popups(warning_img)
        if ui.verbose and dismissed > 1:
            log(f"连续关闭了 {dismissed} 个强化确认弹窗。")
        if ui.is_warning(img):
            raise RuntimeError("强化提示框未能关闭。")
    elif ui.verbose:
        log("本次未出现强化提示框，直接等待强化完成。")

    time.sleep(4.0 if warning_shown else 3.0)
    img = ui.capture()
    if ui.is_warning(img):
        img, dismissed = ui.dismiss_warning_popups(img)
        if ui.verbose:
            log(f"延迟出现的强化确认弹窗已关闭（{dismissed} 个）。")
        if ui.is_warning(img):
            raise RuntimeError("强化完成后仍检测到强化提示框。")
        time.sleep(3.5)
        img = ui.capture()
        if ui.is_warning(img):
            raise RuntimeError("强化完成后仍检测到强化提示框。")
    return img


# ---------------------------------------------------------------------------
# 一轮 5 星强化
# ---------------------------------------------------------------------------


def read_enhancement_target_level(img: np.ndarray) -> tuple[int, float]:
    card = img[
        ENH_TARGET_Y : ENH_TARGET_Y + b.CARD_H,
        ENH_TARGET_X : ENH_TARGET_X + b.CARD_W,
    ]
    return classify_level(card)


@dataclass
class StrategyState:
    """全局三阶段素材策略状态（一次脚本进程内按阶段推进）。"""

    phase: int = 1
    stage1_done: bool = False
    high4_exhausted: bool = False
    peq_exhausted: bool = False


def _finish_round_after_enhancement(
    ui: b.GameUI,
    img: np.ndarray,
    used: int,
    started_below_nine: bool,
    log_plus9_message: str,
) -> Optional[tuple[str, int]]:
    """读取强化后的目标等级；达到本轮目标则返回 (outcome, used)。"""
    lv_after, sc_after = read_enhancement_target_level(img)
    if ui.is_max_level(img) or lv_after == 10:
        if not ui.is_max_level(img):
            time.sleep(1.0)
            img = ui.capture()
        log(f"目标已达到 +10（MAX）。本轮共使用 {used} 件素材。")
        return "max", used
    log(f"强化后目标识别等级：{level_desc(lv_after)}（匹配度 {sc_after:.2f}）")
    if started_below_nine and lv_after == 9:
        log(log_plus9_message)
        return "plus9", used
    return None


def enhance_round(
    ui: b.GameUI,
    args: argparse.Namespace,
    filters: dict,
    state: StrategyState,
) -> tuple[str, int]:
    """按全局三阶段策略运行一轮（或一次阶段切换/完成）。"""
    if state.phase == 1:
        log(
            "【第一阶段】素材优先级 1/3：只用四星+9/+10 强化低于+9的五星，"
            "尽量把五星推到+9；目标到+9即结束本轮，继续下一个低等级五星。"
        )
        target = find_five_star_target(ui, filters, want="below")
        if target is None:
            log("第一阶段完成：五星目标页已没有低于 +9 的目标；进入第二阶段（PEQ-15 强化 +9 五星）。")
            state.stage1_done = True
            state.phase = 2
            return "phase_transition", 0

        ui.open_material_selection()
        used = 0
        while used < args.max_materials:
            if used > 0:
                ui.open_material_selection()
            card, lv, sc, img, tier_text = search_material(
                ui,
                "high4",
                filters,
                first_material=(used == 0),
                dry_run=args.dry_run,
            )
            if card is None:
                state.high4_exhausted = True
                state.phase = 2
                log("第一阶段：四星+9/+10 素材已耗尽，进入第二阶段（用 PEQ-15 强化 +9 五星）。")
                ui.leave_selection()
                return "phase_transition", used
            if args.dry_run:
                ui.leave_selection()
                return "dry_run", 0

            log(
                f"第 {used + 1} 次强化素材：{tier_text}，"
                f"位置 第{card.col + 1}列/顶部y≈{card.top}"
            )
            before = ui.capture()
            if ui.is_warning(before) or ui.is_filter_modal(before):
                raise RuntimeError("素材选择界面状态异常（出现弹窗），已停止。")
            img = confirm_reinforcement(ui)
            used += 1

            finished = _finish_round_after_enhancement(
                ui,
                img,
                used,
                started_below_nine=True,
                log_plus9_message="目标已达到 +9。本轮先停在此等级，下一轮优先把其他五星目标强化到 +9。",
            )
            if finished is not None:
                return finished

        raise RuntimeError(
            f"已使用 {args.max_materials} 件素材仍未完成本轮目标；为防止误操作已停止。"
        )

    if state.phase == 2:
        log(
            "【第二阶段】素材优先级 2/3：只用四星 PEQ-15（不限等级）强化 +9 五星到 +10；"
            "PEQ-15 耗尽或没有 +9 目标后进入第三阶段。"
        )
        target = find_five_star_target(ui, filters, want="nine")
        if target is None:
            log("第二阶段完成：五星目标页已没有 +9 的目标；进入第三阶段（用后两种素材强化 +9 或未达 +9 五星）。")
            state.phase = 3
            return "phase_transition", 0

        ui.open_material_selection()
        used = 0
        while used < args.max_materials:
            if used > 0:
                ui.open_material_selection()
            card, lv, sc, img, tier_text = search_material(
                ui,
                "peq4",
                filters,
                first_material=(used == 0),
                dry_run=args.dry_run,
            )
            if card is None:
                state.peq_exhausted = True
                state.phase = 3
                log("第二阶段：四星 PEQ-15 素材已耗尽，进入第三阶段（用剩余素材强化 +9 或未达 +9 五星）。")
                ui.leave_selection()
                return "phase_transition", used
            if args.dry_run:
                ui.leave_selection()
                return "dry_run", 0

            log(
                f"第 {used + 1} 次强化素材：{tier_text}，"
                f"位置 第{card.col + 1}列/顶部y≈{card.top}"
            )
            before = ui.capture()
            if ui.is_warning(before) or ui.is_filter_modal(before):
                raise RuntimeError("素材选择界面状态异常（出现弹窗），已停止。")
            img = confirm_reinforcement(ui)
            used += 1

            finished = _finish_round_after_enhancement(
                ui,
                img,
                used,
                started_below_nine=False,
                log_plus9_message="",
            )
            if finished is not None:
                return finished

        raise RuntimeError(
            f"已使用 {args.max_materials} 件素材仍未完成本轮目标；为防止误操作已停止。"
        )

    # phase == 3
    log(
        "【第三阶段】素材优先级：剩余四星 PEQ-15 优先，其次三星+二星；"
        "强化 +9 或未达 +9 的五星，仍优先处理低于 +9 的目标并到 +9 结束本轮。"
    )
    target = find_five_star_target(ui, filters, want="auto")
    if target is None:
        log("5星目标页已没有低于 +10 的目标：本次遍历完成。")
        return "complete", 0

    started_below_nine = target.level < 9
    ui.open_material_selection()
    used = 0
    while used < args.max_materials:
        if used > 0:
            ui.open_material_selection()

        card = None
        lv, sc = 0, 0.0
        img = ui.capture()
        tier_text = ""
        if not state.peq_exhausted:
            card, lv, sc, img, tier_text = search_material(
                ui,
                "peq4",
                filters,
                first_material=(used == 0),
                dry_run=args.dry_run,
            )
            if card is None:
                state.peq_exhausted = True
                log("第三阶段：PEQ-15 已耗尽，改用三星 + 二星素材。")
        if card is None:
            card, lv, sc, img, tier_text = search_material(
                ui,
                "low23",
                filters,
                first_material=False,
                dry_run=args.dry_run,
            )

        if args.dry_run:
            if card is None:
                log("[dry-run] 当前阶段未找到可用素材（已扫描到列表底部）。")
            ui.leave_selection()
            return ("dry_run" if card is not None else "no_material"), 0
        if card is None:
            log("素材耗尽：第三阶段没有剩余 PEQ-15，也没有可用的三星/二星素材；本轮停止。")
            ui.leave_selection()
            return "no_material", used

        log(
            f"第 {used + 1} 次强化素材：{tier_text}，"
            f"位置 第{card.col + 1}列/顶部y≈{card.top}"
        )
        before = ui.capture()
        if ui.is_warning(before) or ui.is_filter_modal(before):
            raise RuntimeError("素材选择界面状态异常（出现弹窗），已停止。")
        img = confirm_reinforcement(ui)
        used += 1

        finished = _finish_round_after_enhancement(
            ui,
            img,
            used,
            started_below_nine=started_below_nine,
            log_plus9_message="目标已达到 +9。本轮先停在此等级，下一轮继续优先处理其他低于 +9 的五星。",
        )
        if finished is not None:
            return finished

    raise RuntimeError(
        f"已使用 {args.max_materials} 件素材仍未完成本轮目标；为防止误操作已停止。"
    )


# ---------------------------------------------------------------------------
# 进度与 CLI
# ---------------------------------------------------------------------------


def load_progress() -> dict:
    if not PROGRESS_FILE.exists():
        return {}
    try:
        return json.loads(PROGRESS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_progress(data: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = PROGRESS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(PROGRESS_FILE)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "《少女前线》自动强化5星装备：全局素材优先级 四星+9/+10 -> 四星PEQ-15 -> 二/三星。"
            "第一阶段用四星+9/+10把低于+9五星尽量推到+9；第二阶段用PEQ-15强化+9五星；"
            "第三阶段用剩余PEQ-15和二/三星强化+9或未达+9五星。"
        )
    )
    parser.add_argument("--list-windows", action="store_true", help="列出当前可操作的游戏窗口后退出")
    parser.add_argument("--hwnd", help="指定游戏窗口 HWND（十六进制或十进制）")
    parser.add_argument("--pid", type=int, help="指定游戏进程 PID（有多个游戏窗口时使用）")
    parser.add_argument("--rounds", type=int, default=1, help="运行轮数；每轮完成一个阶段目标：低等级五星强化到+9，或(+9目标)强化到+10（默认 1）")
    parser.add_argument(
        "--until-done",
        action="store_true",
        help="连续运行直到五星目标全部达到+10，或素材耗尽/出错停止（忽略 --rounds 上限）；按三阶段素材优先级自动推进",
    )
    parser.add_argument(
        "--max-materials",
        type=int,
        default=80,
        help="单轮最多使用素材数（防误操作，默认 80）",
    )
    parser.add_argument("--dry-run", action="store_true", help="只验证目标/素材筛选和搜索，不点击素材/不强化")
    parser.add_argument("--verbose", action="store_true", help="输出更多过程信息")
    return parser


def run(args: argparse.Namespace) -> int:
    hwnd, pid = b.resolve_window(args)
    ui = b.GameUI(hwnd, pid, verbose=args.verbose)
    if args.verbose:
        log(f"操作窗口：hwnd={hwnd} pid={pid}")
    log(
        "工作流：强化5星装备（全局素材优先级：四星+9/+10 -> 四星PEQ-15 -> 二/三星；"
        "第一阶段四星+9/+10把低等级五星推到+9 -> 第二阶段PEQ-15强化+9五星 -> 第三阶段剩余素材补全）"
    )

    ui.navigate_to_enhancement()
    filters: dict = {}
    state = StrategyState()
    rounds_done = 0
    old = load_progress()
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    progress = {
        "schema": 1,
        "run_id": run_id,
        "rounds_completed_total": int(old.get("rounds_completed_total", 0)),
        "rounds_completed_this_run": 0,
        "last_outcome": None,
        "last_materials_used": None,
        "updated_at": None,
    }

    dry_run_iters = 0
    while args.until_done or rounds_done < args.rounds:
        outcome, used = enhance_round(ui, args, filters, state)
        progress["phase"] = state.phase
        progress["high4_exhausted"] = state.high4_exhausted
        progress["peq_exhausted"] = state.peq_exhausted
        if outcome == "dry_run":
            log(f"dry-run 完成；未强化、未写进度。（当前阶段：{state.phase}）")
            return 0
        if outcome == "phase_transition":
            if used > 0:
                # 阶段内已消耗部分素材；记录本轮已完成用法并继续下一阶段
                rounds_done += 1
                if not args.dry_run:
                    progress["rounds_completed_total"] += 1
                    progress["rounds_completed_this_run"] = rounds_done
                    progress["last_outcome"] = outcome
                    progress["last_materials_used"] = used
                    progress["updated_at"] = datetime.now().isoformat(timespec="seconds")
                    save_progress(progress)
                log(f"阶段切换：已使用素材 {used} 件，进入阶段 {state.phase}。")
            if args.dry_run:
                dry_run_iters += 1
                if dry_run_iters > 6:
                    log("dry-run 阶段切换次数过多，停止。")
                    return 0
            continue
        if outcome == "complete":
            log("5星装备全部已满 +10，无需继续。")
            break
        if outcome == "no_material":
            if args.dry_run:
                log("dry-run 完成：后续阶段也无可用素材；未强化、未写进度。")
                return 0
            log("本轮因没有可用素材停止；保留当前目标，未写“完成”状态。")
            progress["last_outcome"] = outcome
            progress["last_materials_used"] = used
            progress["updated_at"] = datetime.now().isoformat(timespec="seconds")
            save_progress(progress)
            return 2

        rounds_done += 1
        if not args.dry_run:
            progress["rounds_completed_total"] += 1
            progress["rounds_completed_this_run"] = rounds_done
            progress["last_outcome"] = outcome
            progress["last_materials_used"] = used
            progress["updated_at"] = datetime.now().isoformat(timespec="seconds")
            save_progress(progress)
        log(f"本轮结束：outcome={outcome}，使用素材 {used} 件。")

    return 0


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.list_windows:
        b.list_windows()
        return 0
    if args.rounds < 1:
        raise SystemExit("--rounds 必须 >= 1")
    if args.max_materials < 1:
        raise SystemExit("--max-materials 必须 >= 1")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
