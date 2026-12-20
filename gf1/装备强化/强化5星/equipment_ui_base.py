#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""《少女前线》研发 -> 装备强化 -> 合并同名装备 自动操作脚本。

流程（与人工操作一致）：
  主界面 -> 研发 -> 装备强化
  -> 按装备类型依次遍历：目标页“显示种类”设为“四星 + 单个装备类型”
     （类型在筛选面板里依次单选：光学瞄具/全息瞄具/…/测距仪，共 23 种），
     目标列表超过 12 张时可滚动，因此会从顶部一路滚到底部扫描该类型全部
     四星目标卡片（按卡片顶部横向亮线定位任意滚动位置下的完整卡片）；
     素材页也设为“四星 + 同一个装备类型”，翻页找同名非 +10 素材；
     找到才认为目标可用，否则记录该装备名称已无同名素材并继续检查同类型
     其他名称；该类型全部名称都无可强化目标时才切换下一个装备类型。
  -> 选择素材（与目标同类型）
   -> 在素材列表中从顶部向下翻页，找第一张同名且不是 +10 的装备
   -> 依次点击 素材确定 / 强化确定 / 高星提示确定
   -> 重复选素材，直到目标卡片为 +10（界面显示 MAX）
     或素材列表翻到底也没有同名素材。
  -> 进度保存在 state/target_progress.json（schema3）：记录已完成的装备类型，
     以及每个类型下已确认没有同名素材的装备名称灰度模板（state/name_refs/）。
     no_material 只结束该名称，同类型其他名称仍会继续查找；+10 目标从列表
     移除后无需维护易错的卡片索引。默认按一轮运行；--until-done 可连续遍历
     直到所选装备类型全部检查完成。

脚本只操作鼠标和窗口，不读取或修改游戏数据。
"""

from __future__ import annotations

import argparse
import ctypes
import json
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import numpy as np
from PIL import Image, ImageGrab


# ---------------------------------------------------------------------------
# 固定 UI 参数（以 1280x720 客户区为基准；实际窗口按比例换算）
# ---------------------------------------------------------------------------

TITLE = "少女前线"
WINDOW_CLASS = "UnityWndClass"
REF_W, REF_H = 1280, 720

APP_DIR = Path(__file__).resolve().parent
ASSET_DIR = APP_DIR / "assets"
STATE_DIR = APP_DIR / "state"
TARGET_PROGRESS_FILE = STATE_DIR / "target_progress.json"
NAME_REFS_DIR = STATE_DIR / "name_refs"
CARD_COUNT = 12

# 6 列 x 2 行卡片；坐标是卡片左上角，卡片大小 164x290。
CARD_XS = (18, 197, 376, 554, 733, 912)
CARD_YS = (109, 412)
CARD_W, CARD_H = 164, 290

# 名称文字所在的小区域。第一行和第二行有 1px 的排版差异。
NAME_DX = 6
NAME_DY = (155, 156)
NAME_W, NAME_H = 146, 31
NAME_MATCH_THRESHOLD = 0.87
# 同名整条 NCC 很高（长名称中 6/7 个字相同即可超过 0.87），但仅一个字符不同的
# 名称（如 IOP T3外骨骼 / IOP X3外骨骼）整条相似度仍可能到 0.87~0.93，与同名
# 波动范围重叠。因此额外要求名称文字区域内每个 20px 局部窗口都高度相关，避免
# 把只差一个字的装备当成同名素材。
NAME_LOCAL_WINDOW = 20
NAME_LOCAL_STEP = 4
NAME_LOCAL_MIN_STD = 10.0
NAME_LOCAL_THRESHOLD = 0.75

# 素材列表滚动搜索参数（客户区 1280x720）。
# 完整卡片必须位于列表可视区 [FULL_CARD_TOP_MIN, FULL_CARD_TOP_MAX] 内。
LIST_AREA = (10, 97, 1090, 713)  # x0, y0, x1, y1
FULL_CARD_TOP_MIN = 100
FULL_CARD_TOP_MAX = 422
NAME_SCAN_Y_MIN = 245
NAME_SCAN_Y_MAX = 590
SCROLL_STEP_NOTCHES = 4          # 4 格滚轮约 252px，小于卡片完整可见窗口 322px
SCROLL_TOP_NOTCHES = 120
MAX_MATERIAL_SCROLL_STEPS = 400
MAX_TARGET_SCROLL_STEPS = 200    # 目标列表同样可滚动；按需一直向下扫描到 4 星卡片末尾
TARGET_STAR_MIN_PIXELS = 180     # 四星卡右上角 4 颗橙色星标的有效像素数（实测约 250~272）

# 选择素材后游戏可能在列表上方弹出提示条（例如“当前选择素材，已足够强化
# 该装备至上限。”）。该提示条会覆盖部分卡片，但列表本身没有移动；做选中
# 校验时排除这一固定区域，仍检查其余列表区域是否保持不变。
TOAST_AVOID_ZONE = (240, 115, 1010, 275)

# 名称文字是四星绿色，+10 角标是青色三角形和白色文字。
TARGET_FILTER_HEADER = (1155, 267)
MATERIAL_FILTER_HEADER = (1155, 126)
FOUR_STAR_CELL = (766, 177)
FOUR_STAR_BG_BOX = (745, 195, 800, 210)  # 四星按钮内一小块纯色区域

# “显示种类”筛选面板（目标页、素材页布局相同）。面板内可滚动；滚到顶部
# 可见“星级 + 配件”共 8 个类型，滚到底部可见“弹匣 + 人形”共 15 个类型。
FILTER_RESET_BTN = (660, 682)
FILTER_CONFIRM_BTN = (850, 682)  # 取按钮左半部分，避开右下角可能出现的 Steam 通知遮挡
FILTER_WHEEL_POS = (800, 450)
FILTER_SCROLL_TO_TOP_NOTCHES = 120
FILTER_SCROLL_TO_BOTTOM_NOTCHES = 60

# 装备类型（“显示种类”面板里，四星下方的可选项；按界面从上到下、从左到右）
# (名称, (参考坐标), 是否需要把面板滚到底部再点)
EQUIP_TYPE_CELLS: dict[str, tuple[tuple[int, int], bool]] = {
    # ---- 面板顶部视图：配件 ----
    "光学瞄具": ((617, 395), False),
    "全息瞄具": ((798, 395), False),
    "红点瞄具": ((978, 395), False),
    "夜战装备": ((617, 484), False),
    "消音器": ((798, 484), False),
    "备用瞄具": ((978, 484), False),
    "特殊配件": ((617, 574), False),
    "喉缩管": ((798, 574), False),
    # ---- 面板底部视图：弹匣 ----
    "穿甲弹": ((617, 214), True),
    "状态弹": ((798, 214), True),
    "霰弹": ((978, 214), True),
    "高速弹": ((617, 304), True),
    "特殊穿甲弹": ((798, 304), True),
    "特殊弹匣": ((978, 304), True),
    # ---- 面板底部视图：人形 ----
    "芯片": ((617, 426), True),
    "外骨骼": ((798, 426), True),
    "防弹插板": ((978, 426), True),
    "勋章": ((617, 516), True),
    "弹链箱": ((798, 516), True),
    "伪装披风": ((978, 516), True),
    "特殊人形": ((617, 606), True),
    "固定脚架": ((798, 606), True),
    "测距仪": ((978, 606), True),
}
EQUIP_TYPES: tuple[str, ...] = tuple(EQUIP_TYPE_CELLS.keys())
EQUIP_TYPE_SET = frozenset(EQUIP_TYPES)

# 目标卡片槽位里“鲜艳像素”占比超过该阈值就认为有卡片；空白/模糊背景约
# 0.00~0.11（含两个固定背景亮斑槽位），真实四星/五星卡片约 0.18~0.31。
CARD_VIVID_THRESHOLD = 0.15

CLICK_RD = (955, 288)
CLICK_ENHANCEMENT = (83, 245)
CLICK_TARGET_SLOT = (315, 370)
CLICK_MATERIAL_SLOT = (540, 196)
CLICK_BACK = (105, 46)
CLICK_MATERIAL_CONFIRM = (1172, 646)
CLICK_MAIN_CONFIRM = (1170, 636)
CLICK_WARNING_CONFIRM = (770, 624)
# “当前提供的开发值已远远超出最大等级所需开发值……”提示框的确定按钮位置不同。
CLICK_OVERCAP_CONFIRM = (740, 490)
# 不悬停在卡片上、也不会点到按钮的空白位置；用于截图/校验前移开鼠标。
NEUTRAL_CURSOR = (640, 86)

# 模板文件名、模板在 1280x720 画面中的左上角、匹配阈值。
TEMPLATES: dict[str, tuple[str, int, int, float]] = {
    "main": ("main_battle.png", 806, 370, 0.72),
    "rd_page": ("rd_header.png", 220, 16, 0.72),
    "enhancement": ("enh_header.png", 240, 118, 0.78),
    "target_list": ("target_order.png", 1098, 110, 0.75),
    "material_list": ("mat_helper.png", 1098, 470, 0.75),
    "filter_modal": ("filter_title.png", 522, 105, 0.80),
    "filter_panel": ("filter_panel.png", 522, 652, 0.80),  # 面板底部“重置”按钮（不受滚动/右侧遮挡影响）
    "warning": ("warn_tip.png", 600, 78, 0.80),
    "overcap_warning": ("overcap_tip.png", 300, 250, 0.80),
    "max_level": ("max_label.png", 842, 543, 0.82),
}


# ---------------------------------------------------------------------------
# 纯图像工具（可离线单元测试）
# ---------------------------------------------------------------------------


def ncc(a: np.ndarray, b: np.ndarray) -> float:
    """归一化互相关，兼容不同亮度；返回约 [-1, 1]。"""
    a = np.asarray(a, dtype=np.float32).reshape(-1)
    b = np.asarray(b, dtype=np.float32).reshape(-1)
    a = a - a.mean()
    b = b - b.mean()
    den = float(np.sqrt(float(np.dot(a, a)) * float(np.dot(b, b))))
    if den <= 1e-9:
        return 0.0
    return float(np.dot(a, b) / den)


def name_local_min_ncc(a: np.ndarray, b: np.ndarray) -> float:
    """名称条文字的局部窗口最小 NCC，用于识别只差一个字的相近名称。

    忽略模板为空白/纯背景的窗口（商品名长短不同时末尾可能是空白）；
    对有文字的区域逐 20px 滑窗计算 NCC，只要有一个局部窗口差异明显，
    就说明并非同名（例如 T3 与 X3）。
    """
    aa = np.asarray(a, dtype=np.float32)
    bb = np.asarray(b, dtype=np.float32)
    if aa.shape != bb.shape or aa.shape[1] < NAME_LOCAL_WINDOW:
        return 1.0
    scores: list[float] = []
    for x in range(0, aa.shape[1] - NAME_LOCAL_WINDOW + 1, NAME_LOCAL_STEP):
        ta = aa[:, x : x + NAME_LOCAL_WINDOW]
        if float(np.std(ta)) < NAME_LOCAL_MIN_STD:
            continue
        scores.append(ncc(ta, bb[:, x : x + NAME_LOCAL_WINDOW]))
    if not scores:
        return 1.0
    return float(min(scores))


def to_gray(rgb: np.ndarray) -> np.ndarray:
    arr = np.asarray(rgb, dtype=np.float32)
    return arr[..., 0] * 0.299 + arr[..., 1] * 0.587 + arr[..., 2] * 0.114


@dataclass(frozen=True)
class CardPos:
    col: int
    row: int
    x: int
    y: int

    @property
    def center(self) -> tuple[int, int]:
        # 点物品图像中部，卡片任意位置都可选中。
        return self.x + 82, self.y + 110


CARDS: tuple[CardPos, ...] = tuple(
    CardPos(col, row, x, y)
    for row, y in enumerate(CARD_YS)
    for col, x in enumerate(CARD_XS)
)


def card_crop(img: np.ndarray, card: CardPos) -> np.ndarray:
    return img[card.y : card.y + CARD_H, card.x : card.x + CARD_W]


def card_name_gray(img: np.ndarray, card: CardPos) -> np.ndarray:
    """截取卡片名称区域，返回灰度图。"""
    y = card.y + NAME_DY[card.row]
    x = card.x + NAME_DX
    return to_gray(img[y : y + NAME_H, x : x + NAME_W])


def _make_plus10_mask(width: int = CARD_W, height: int = CARD_H) -> np.ndarray:
    """+N 角标所在右下角的三角形区域（卡片局部坐标）。"""
    yy, xx = np.mgrid[0:height, 0:width]
    dx = (width - 2) - xx      # 右边界内 2px
    dy = (height - 141) - yy   # 角标底边在卡片 y=149 附近
    return (dx >= 0) & (dy >= 0) & ((dx + dy) <= 39)


PLUS10_MASK = _make_plus10_mask()


def is_plus_ten_card(card_rgb: np.ndarray) -> bool:
    """通过右下角青色角标里的白色字体宽度判断是否 +10。

    普通 +N（N 为一位数）的白色字宽约 18~20px；+10 约 25px。
    只检查角标三角形内部，避免被物品图标上的青色/白色图案干扰。
    这不是 OCR，只用于排除 +10 素材。
    """
    arr = np.asarray(card_rgb, dtype=np.int16)
    if arr.shape[0] != CARD_H or arr.shape[1] != CARD_W:
        return False
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    teal = (g > 110) & (b > 90) & (r < 90) & ((g - r) > 50) & PLUS10_MASK
    if int(teal.sum()) < 250:
        return False

    white = (r > 190) & (g > 190) & (b > 190) & PLUS10_MASK
    near_teal = teal.copy()
    for oy in range(-3, 4):
        for ox in range(-3, 4):
            near_teal |= np.roll(np.roll(teal, oy, axis=0), ox, axis=1)
    glyphs = white & near_teal
    xs = np.where(glyphs)[1]
    if xs.size == 0:
        return False
    return int(xs.max() - xs.min() + 1) >= 22


def card_mean_abs_diffs(a: np.ndarray, b: np.ndarray) -> list[float]:
    """两张截图中 12 张卡片区域的逐卡平均绝对差，用于判断选中的是哪张卡。"""
    aa = np.asarray(a, dtype=np.float32)
    bb = np.asarray(b, dtype=np.float32)
    return [
        float(np.mean(np.abs(card_crop(aa, card) - card_crop(bb, card))))
        for card in CARDS
    ]


@dataclass(frozen=True)
class MaterialHit:
    """滚动搜索找到的一张完整可选同名素材卡（客户区坐标）。"""

    col: int
    card_top: int
    name_y: int
    similarity: float

    @property
    def x(self) -> int:
        return CARD_XS[self.col]

    @property
    def center(self) -> tuple[int, int]:
        return self.x + 82, self.card_top + 110


def scan_name_hits(
    img: np.ndarray,
    name_ref: np.ndarray,
    threshold: float = NAME_MATCH_THRESHOLD,
) -> list[MaterialHit]:
    """在当前截图中寻找完整可见的同名素材卡，返回按列表顺序排列的候选。

    素材列表可以处于任意滚动偏移；名称条会出现在任意 y，因此这里在每一列
    沿 y 方向滑动名称模板，而不依赖固定的 12 张卡片网格。只接受整张卡片
    都在列表可视区内（不存在被顶部栏或底部裁掉的卡片）。
    """
    gray = to_gray(img)
    height, width = gray.shape
    template = np.asarray(name_ref, dtype=np.float32)
    if template.shape != (NAME_H, NAME_W):
        raise ValueError(f"名称模板尺寸应为 {(NAME_H, NAME_W)}，实际 {template.shape}")

    raw: list[tuple[int, int, float]] = []
    y_lo = max(0, NAME_SCAN_Y_MIN)
    y_hi = min(height - NAME_H, NAME_SCAN_Y_MAX)
    for col, card_x in enumerate(CARD_XS):
        x = card_x + NAME_DX
        if x + NAME_W > width:
            continue
        strip = gray[:, x : x + NAME_W]
        # 多算上下各 1px 用于判断局部极大值。
        scores = {
            y: ncc(strip[y : y + NAME_H], template)
            for y in range(max(0, y_lo - 1), min(height - NAME_H, y_hi + 1) + 1)
        }
        for y in range(y_lo, y_hi + 1):
            score = scores.get(y, 0.0)
            if score < threshold:
                continue
            if score < scores.get(y - 1, -1.0) or score < scores.get(y + 1, -1.0):
                continue
            # 整条 NCC 只能确认大部分文字相同；再查局部窗口，防止 T3 / X3
            # 这类只差一个字的名称因其余文字相同而被误判为同名素材。
            if name_local_min_ncc(template, strip[y : y + NAME_H]) < NAME_LOCAL_THRESHOLD:
                continue
            card_top = y - NAME_DY[0]
            if not (FULL_CARD_TOP_MIN <= card_top <= FULL_CARD_TOP_MAX):
                continue
            raw.append((col, y, score))

    # 同一张卡因像素取整偶尔会在相邻 y 出现两个峰，保留分数更高的一个。
    raw.sort(key=lambda item: (item[0], item[1]))
    deduped: list[tuple[int, int, float]] = []
    for col, y, score in raw:
        if deduped and deduped[-1][0] == col and abs(deduped[-1][1] - y) <= 2:
            if score > deduped[-1][2]:
                deduped[-1] = (col, y, score)
            continue
        deduped.append((col, y, score))

    hits: list[MaterialHit] = []
    for col, y, score in deduped:
        hits.append(
            MaterialHit(
                col=col,
                card_top=y - NAME_DY[0],
                name_y=y,
                similarity=score,
            )
        )
    hits.sort(key=lambda hit: (hit.card_top, hit.col))
    return hits


@dataclass(frozen=True)
class TargetCardHit:
    """目标列表滚动后识别到的一张完整可见四星目标卡（客户区坐标）。"""

    col: int
    card_top: int
    stars: int

    @property
    def x(self) -> int:
        return CARD_XS[self.col]

    @property
    def center(self) -> tuple[int, int]:
        return self.x + 82, self.card_top + 110


def target_card_border_top(
    img: np.ndarray, card_x: int, approx_top: int, radius: int = 12
) -> Optional[int]:
    """在近似顶部附近寻找四星卡顶部那条横向浅灰亮线，精确定位卡片顶部。

    卡面中部若恰好有橙色图案，单靠星标橙色像素可能产生误峰；真实卡片顶部
    则有一条贯穿卡宽（x+8..x+156）的浅灰/白色亮线，行内低饱和亮像素占比接近
    1.0，而卡面内部任意 y 处的亮色区域占比明显更低。该函数既用于过滤误峰，
    也把星标平台中心估计的 1~2px（甚至五星卡十几 px）误差校准到真实边框行。
    """
    arr = np.asarray(img, dtype=np.float32)
    lo = max(FULL_CARD_TOP_MIN - 5, approx_top - radius)
    hi = min(FULL_CARD_TOP_MAX + 5, approx_top + radius)
    best_score: Optional[tuple[float, float]] = None
    best_y: Optional[int] = None
    for y in range(lo, hi + 1):
        if y < 0 or y >= arr.shape[0]:
            continue
        row = arr[y, card_x + 8 : card_x + 156]
        bright = row.mean(axis=1)
        sat = row.max(axis=1) - row.min(axis=1)
        grayfrac = float(((bright > 110) & (sat < 50)).mean())
        mean_bright = float(bright.mean())
        if grayfrac < 0.75 or mean_bright < 150.0:
            continue
        score = (grayfrac, mean_bright)
        if best_score is None or score > best_score:
            best_score = score
            best_y = y
    return best_y


def scan_target_cards(img: np.ndarray) -> list[TargetCardHit]:
    """识别目标列表中当前完整可见的四星卡片，支持任意滚动偏移。

    四星卡右上角固定有 4 颗橙色星星（中心行位置随卡片顶部平移）。卡片滚动
    到任意 y 后，星标区域（相对卡片顶部约 y+4..y+22）在候选 top 的滑动窗口
    里会形成明显的高分平台；取平台中心作为卡片顶部。只接受完整位于列表
    可视区 [FULL_CARD_TOP_MIN, FULL_CARD_TOP_MAX] 内的卡片，避免点击被顶部
    栏或底部裁掉的卡。返回按从上到下、同一行从左到右排列。
    """
    arr = np.asarray(img, dtype=np.int16)
    if arr.ndim != 3 or arr.shape[0] < REF_H or arr.shape[1] < REF_W:
        return []
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    orange = (
        (r > 165)
        & (g > 90)
        & (g < 215)
        & (b < 105)
        & ((r - b) > 75)
    )

    hits: list[TargetCardHit] = []
    top_min = FULL_CARD_TOP_MIN
    top_max = FULL_CARD_TOP_MAX
    for col, card_x in enumerate(CARD_XS):
        strip = orange[:, card_x + 65 : card_x + 150]
        row_sums = strip.sum(axis=1)
        prefix = np.concatenate(([0], np.cumsum(row_sums, dtype=np.int32)))
        # 对每个候选 top，统计 [top+4, top+22) 的橙色像素总数
        tops = np.arange(top_min, top_max + 1)
        counts = prefix[tops + 22] - prefix[tops + 4]
        active = counts >= TARGET_STAR_MIN_PIXELS

        runs: list[tuple[int, int]] = []
        start: Optional[int] = None
        for idx, flag in enumerate(active):
            if flag and start is None:
                start = idx
            elif not flag and start is not None:
                runs.append((start, idx - 1))
                start = None
        if start is not None:
            runs.append((start, len(active) - 1))

        for s, e in runs:
            if e - s < 2:
                continue
            # 平台中心是卡片顶部近似值；再用卡片顶部横向亮线校准并剔除卡面误峰。
            approx_top = int(round((int(tops[s]) + int(tops[e])) / 2.0))
            border_top = target_card_border_top(img, card_x, approx_top)
            if border_top is None:
                continue
            if border_top < FULL_CARD_TOP_MIN or border_top > FULL_CARD_TOP_MAX:
                continue
            hits.append(
                TargetCardHit(
                    col=col,
                    card_top=border_top,
                    stars=int(counts[s : e + 1].max()),
                )
            )

    # 同一行不同列的检测 y 可能相差 1~2px；按行带归并，再按列从左到右。
    hits.sort(key=lambda hit: (hit.card_top // 150, hit.col))
    return hits


def target_card_name_gray(img: np.ndarray, card: TargetCardHit) -> np.ndarray:
    """截取滚动目标页上某张卡片名称条，作为同名比对模板（灰度）。"""
    x = card.x + NAME_DX
    y = card.card_top + NAME_DY[0]
    return to_gray(img[y : y + NAME_H, x : x + NAME_W])


def name_ref_similarity(a: np.ndarray, b: np.ndarray, max_shift: int = 3) -> float:
    """比较两个名称条灰度模板，允许 1~3px 垂直偏移（不同行/滚动位置抗锯齿差异）。

    目标卡在不同列、不同滚动步中检测到的 card_top 可能有 1~2px 误差，
    导致截取到的名称条整体上下平移；这里对垂直方向小幅滑动取最大 NCC。
    """
    aa = np.asarray(a, dtype=np.float32)
    bb = np.asarray(b, dtype=np.float32)
    if aa.shape[1] != bb.shape[1]:
        return 0.0
    h = min(aa.shape[0], bb.shape[0])
    if h <= max_shift * 2:
        return 0.0
    best = 0.0
    for dy in range(-max_shift, max_shift + 1):
        if dy >= 0:
            a_crop = aa[dy:h]
            b_crop = bb[: h - dy]
        else:
            a_crop = aa[: h + dy]
            b_crop = bb[-dy:h]
        if a_crop.size == 0 or b_crop.size == 0:
            continue
        if name_local_min_ncc(a_crop, b_crop) < NAME_LOCAL_THRESHOLD:
            continue
        best = max(best, ncc(a_crop, b_crop))
    return best


def four_star_selected(img: np.ndarray) -> bool:
    """筛选框中“四星”按钮是否为橙色选中状态。"""
    x0, y0, x1, y1 = FOUR_STAR_BG_BOX
    region = np.asarray(img[y0:y1, x0:x1], dtype=np.float32).reshape(-1, 3)
    med = np.median(region, axis=0)
    # 选中按钮为橙色，未选中为灰白（三通道接近且 >=200）；按偏橙 + R-B 差值判定更稳
    return bool(med[0] > 140 and med[1] > 80 and (med[0] - med[2]) > 70)


def filter_cell_selected(img: np.ndarray, center: tuple[int, int]) -> bool:
    """筛选面板里某个类型按钮是否为橙色选中状态。"""
    cx, cy = center
    region = np.asarray(img[cy - 35 : cy + 25, cx - 65 : cx + 65], dtype=np.int32)
    # 橙色选中按钮的 R 中位数会受图标/文字遮挡降低。改用橙色像素占比：
    # 选中时整块底色为橙色（占比通常 0.6~0.9），未选中时灰白底占比为 0；
    # 即使右下角 Steam 通知遮住部分按钮，上方仍保留约 0.58 的橙色占比。
    orange = (
        (region[:, :, 0] > 140)
        & (region[:, :, 1] > 80)
        & ((region[:, :, 0] - region[:, :, 2]) > 70)
    )
    return bool(float(orange.mean()) > 0.25)


def slot_has_card(img: np.ndarray, card: CardPos) -> bool:
    """目标页某个卡片槽位里是否有真实卡片（空白/模糊背景时没有鲜艳色块）。"""
    crop = card_crop(img, card).astype(np.int16)
    mx = crop.max(axis=2)
    mn = crop.min(axis=2)
    vivid = float(((mx > 150) & ((mx - mn) > 60)).mean())
    return vivid > CARD_VIVID_THRESHOLD


def target_list_has_cards(img: np.ndarray) -> bool:
    return any(slot_has_card(img, card) for card in CARDS)


def template_score(
    img: np.ndarray,
    template: np.ndarray,
    x: int,
    y: int,
    search: int = 2,
) -> float:
    """在 (x,y) 附近小范围搜索模板的最佳 NCC，容忍 1~2px 缩放误差。"""
    arr = np.asarray(img, dtype=np.float32)
    tpl = np.asarray(template, dtype=np.float32)
    th, tw = tpl.shape[:2]
    best = -1.0
    for oy in range(-search, search + 1):
        for ox in range(-search, search + 1):
            yy, xx = y + oy, x + ox
            if yy < 0 or xx < 0 or yy + th > arr.shape[0] or xx + tw > arr.shape[1]:
                continue
            sub = arr[yy : yy + th, xx : xx + tw]
            best = max(best, ncc(sub, tpl))
    return best


# ---------------------------------------------------------------------------
# Win32 基础
# ---------------------------------------------------------------------------

IS_WINDOWS = sys.platform == "win32"
user32 = ctypes.windll.user32 if IS_WINDOWS else None
kernel32 = ctypes.windll.kernel32 if IS_WINDOWS else None

if IS_WINDOWS:
    # 让截图和鼠标坐标使用物理像素（本机 125% 缩放，游戏客户区仍是 1280x720）。
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass

    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.SetCursorPos.restype = wintypes.BOOL
    user32.mouse_event.argtypes = [
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    user32.mouse_event.restype = None
    user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_void_p]
    user32.keybd_event.restype = None
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.ClientToScreen.restype = wintypes.BOOL
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetClientRect.restype = wintypes.BOOL
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _new_progress_run_id() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S_%f")


def _name_ref_dir(run_id: str, equip_type: str) -> Path:
    type_idx = EQUIP_TYPES.index(equip_type) + 1
    return NAME_REFS_DIR / run_id / f"{type_idx:02d}"


def _load_name_refs(run_id: str, equip_type: str) -> list[np.ndarray]:
    folder = _name_ref_dir(run_id, equip_type)
    if not folder.is_dir():
        return []
    refs: list[np.ndarray] = []
    for path in sorted(folder.glob("*.png")):
        try:
            arr = np.asarray(Image.open(path).convert("L"), dtype=np.float32)
        except (OSError, ValueError):
            continue
        if arr.shape == (NAME_H, NAME_W):
            refs.append(arr)
    return refs


def _save_name_ref(run_id: str, equip_type: str, ref: np.ndarray) -> Path:
    folder = _name_ref_dir(run_id, equip_type)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    path = folder / f"name_{stamp}_{time.time_ns() % 100000}.png"
    arr = np.clip(np.asarray(ref, dtype=np.float32), 0, 255).astype(np.uint8)
    Image.fromarray(arr, mode="L").save(path)
    return path


@dataclass
class TargetProgress:
    """schema 3：按装备类型遍历全部可滚动目标列表的持久化进度。

    不再记录脆弱的“第几张卡片”索引（目标被 +10 移除后会前移、列表还会滚动）。
    改为记录：
      - finished_types：已确认没有可强化目标的装备类型；
      - 每个类型下 exhausted_names：已经确认“没有同名非 +10 素材”的装备名称模板
        （名称条灰度图保存在 state/name_refs/<run_id>/<类型编号>/）。
    no_material 只代表该“名称”已无可用同名素材，同类型其他名称仍会继续扫描。
    """

    run_id: str
    equip_type: Optional[str] = None
    finished_types: list[str] = field(default_factory=list)
    finished_all_types: bool = False
    last_outcome: Optional[str] = None
    migrated_from: Optional[int] = None
    _exhausted: dict[str, list[np.ndarray]] = field(default_factory=dict, repr=False)

    @classmethod
    def fresh(cls) -> "TargetProgress":
        return cls(run_id=_new_progress_run_id())

    @classmethod
    def load(cls) -> "TargetProgress":
        try:
            raw = json.loads(TARGET_PROGRESS_FILE.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, ValueError, TypeError):
            return cls.fresh()
        if not isinstance(raw, dict):
            return cls.fresh()
        schema = raw.get("schema")
        if schema != 3:
            # schema1（四星整体列表滑窗）和 schema2（按类型固定 12 张卡片游标）
            # 都不适用于“目标列表可滚动 + 按名称持久化耗尽状态”的新遍历方式。
            # 升级后按所选装备类型顺序从头扫描；旧状态不用于跳过任何类型，
            # 避免把之前只手工跑过的部分类型误判为已完成。
            inst = cls.fresh()
            try:
                inst.migrated_from = int(schema) if schema is not None else 1
            except (TypeError, ValueError):
                inst.migrated_from = 1
            return inst

        run_id = raw.get("run_id")
        if not isinstance(run_id, str) or not run_id.strip():
            run_id = _new_progress_run_id()
        equip_type = raw.get("equip_type")
        if equip_type not in EQUIP_TYPE_SET:
            equip_type = None
        finished_raw = raw.get("finished_types", [])
        finished = [
            t for t in finished_raw
            if isinstance(t, str) and t in EQUIP_TYPE_SET
        ] if isinstance(finished_raw, list) else []
        return cls(
            run_id=run_id,
            equip_type=equip_type,
            finished_types=list(dict.fromkeys(finished)),
            finished_all_types=bool(raw.get("finished_all_types", False)),
            last_outcome=raw.get("last_outcome"),
        )

    def exhausted_refs(self, equip_type: str) -> list[np.ndarray]:
        if equip_type not in self._exhausted:
            self._exhausted[equip_type] = _load_name_refs(self.run_id, equip_type)
        return self._exhausted[equip_type]

    def is_name_exhausted(self, equip_type: str, ref: np.ndarray) -> bool:
        return any(
            name_ref_similarity(ref, old) >= NAME_MATCH_THRESHOLD
            for old in self.exhausted_refs(equip_type)
        )

    def mark_exhausted(self, equip_type: str, ref: np.ndarray) -> bool:
        """记录某个名称已无可用同名素材（持久化名称模板，供重开列表后跳过）。"""
        if self.is_name_exhausted(equip_type, ref):
            return False
        self._exhausted.setdefault(equip_type, []).append(np.asarray(ref, dtype=np.float32))
        _save_name_ref(self.run_id, equip_type, ref)
        return True

    def mark_type_finished(self, equip_type: str) -> None:
        if equip_type not in self.finished_types:
            self.finished_types.append(equip_type)

    def save(self) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        data = {
            "schema": 3,
            "run_id": self.run_id,
            "equip_type": self.equip_type if self.equip_type in EQUIP_TYPE_SET else None,
            "equip_type_index": (
                EQUIP_TYPES.index(self.equip_type) + 1
                if self.equip_type in EQUIP_TYPE_SET
                else None
            ),
            "finished_types": list(self.finished_types),
            "finished_all_types": bool(self.finished_all_types),
            "last_outcome": self.last_outcome,
            "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "note": "schema3：目标列表可滚动遍历全部四星卡片。finished_types 为已确认"
            "没有可强化目标的类型；每个类型下已确认无同名素材的装备名称模板保存在 "
            "state/name_refs/<run_id>/<类型编号>/。no_material 只结束该名称，同类型其他"
            "名称仍会继续查找；+10 目标从列表移除后也无需维护卡片索引。",
        }
        tmp = TARGET_PROGRESS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(TARGET_PROGRESS_FILE)


def parse_equip_types_arg(text: str) -> list[str]:
    """解析 --equip-types 参数（中文逗号/顿号/英文逗号分隔；“全部/all”= 全部类型）。"""
    norm = text.replace("，", ",").replace("、", ",").replace(";", ",").replace("；", ",")
    parts = [p.strip() for p in norm.split(",") if p.strip()]
    if not parts:
        return []
    if any(p.lower() in {"all", "全部", "所有"} for p in parts):
        return list(EQUIP_TYPES)
    unknown = [p for p in parts if p not in EQUIP_TYPE_SET]
    if unknown:
        raise ValueError(
            "未知的装备类型：" + "、".join(unknown) + "\n可用类型：" + "、".join(EQUIP_TYPES)
        )
    result: list[str] = []
    for p in parts:
        if p not in result:
            result.append(p)
    return result


def _process_path(pid: int) -> str:
    """仅用于 --list-windows 显示 exe 路径，帮助区分 Steam/Epic 两个实例。"""
    if not IS_WINDOWS:
        return ""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value
    finally:
        kernel32.CloseHandle(h)
    return ""


def enum_game_windows() -> list[tuple[int, int]]:
    """返回 [(hwnd, pid)]，仅包含可见的“少女前线” Unity 窗口。"""
    if not IS_WINDOWS:
        return []
    result: list[tuple[int, int]] = []
    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        title = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, title, n + 1)
        if title.value != TITLE:
            return True
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls, 256)
        if cls.value != WINDOW_CLASS:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        result.append((int(hwnd), int(pid.value)))
        return True

    user32.EnumWindows(enum_proc(callback), 0)
    return result


def client_rect(hwnd: int) -> tuple[int, int, int, int]:
    """返回客户区左上角屏幕坐标和宽高：x, y, width, height。"""
    rect = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        raise RuntimeError("GetClientRect 失败")
    origin = wintypes.POINT(0, 0)
    if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
        raise RuntimeError("ClientToScreen 失败")
    return int(origin.x), int(origin.y), int(rect.right), int(rect.bottom)


def list_windows() -> None:
    wins = enum_game_windows()
    if not wins:
        print("没有找到可见的“少女前线”窗口（UnityWndClass）。")
        return
    fg = user32.GetForegroundWindow()
    print(f"找到 {len(wins)} 个“少女前线”窗口：")
    for hwnd, pid in wins:
        x, y, w, h = client_rect(hwnd)
        print(
            f"  hwnd={hwnd} pid={pid} client=({x},{y}) {w}x{h} "
            f"foreground={hwnd == fg} minimized={bool(user32.IsIconic(hwnd))}"
        )
        path = _process_path(pid)
        if path:
            print(f"    exe: {path}")


def resolve_window(args: argparse.Namespace) -> tuple[int, int]:
    wins = enum_game_windows()
    if not wins:
        raise SystemExit(
            "没有找到可见的“少女前线”窗口。请先启动游戏，并确认窗口没有最小化。"
        )

    if args.hwnd:
        picked = [w for w in wins if w[0] == int(args.hwnd, 0)]
        if not picked:
            raise SystemExit(f"没有找到 hwnd={args.hwnd} 的“少女前线”窗口。")
        return picked[0]
    if args.pid:
        picked = [w for w in wins if w[1] == args.pid]
        if not picked:
            raise SystemExit(f"没有找到 pid={args.pid} 的“少女前线”窗口。")
        return picked[0]

    fg = user32.GetForegroundWindow()
    for w in wins:
        if w[0] == fg:
            return w
    if len(wins) == 1:
        return wins[0]

    print("检测到多个“少女前线”窗口，但当前都没有处于前台，无法判断要操作哪一个：")
    for hwnd, pid in wins:
        x, y, w, h = client_rect(hwnd)
        print(
            f"  hwnd={hwnd} pid={pid} client=({x},{y}) {w}x{h} "
            f"exe={_process_path(pid)}"
        )
    print("请点击要操作的游戏窗口后重试，或运行：")
    print("  python merge_same_equipment.py --list-windows")
    print("  python merge_same_equipment.py --pid <pid>")
    raise SystemExit(2)


# ---------------------------------------------------------------------------
# 游戏窗口控制器
# ---------------------------------------------------------------------------


@dataclass
class TargetInfo:
    name_ref: np.ndarray
    row: int
    col: int
    list_index: int = 0
    card_top: int = 0


class NoTargetAvailable(RuntimeError):
    pass


@dataclass
class RoundOutcome:
    reason: str  # max / no_material / dry_run
    used: int


@dataclass
class PreparedTarget:
    """已经选中、并且确认至少有一件同名非 +10 素材的目标。"""

    target: TargetInfo
    material_hit: MaterialHit
    material_img: np.ndarray
    material_scroll_steps: int
    material_skipped_plus10: int


@dataclass
class TargetSearchResult:
    """目标可用性遍历的结果。"""

    prepared: Optional[PreparedTarget]
    attempted: bool
    last_target_index: Optional[int]


class GameUI:
    def __init__(self, hwnd: int, pid: int, verbose: bool = False):
        if not IS_WINDOWS:
            raise RuntimeError("本脚本只能在 Windows 桌面环境中运行。")
        self.hwnd = int(hwnd)
        self.pid = int(pid)
        self.verbose = verbose
        self._templates: dict[str, np.ndarray] = {}
        for key, (filename, _x, _y, _threshold) in TEMPLATES.items():
            path = ASSET_DIR / filename
            if not path.is_file():
                raise RuntimeError(f"模板文件不存在：{path}")
            self._templates[key] = np.asarray(
                Image.open(path).convert("RGB"), dtype=np.float32
            )

    # ----- 窗口和截图 -----

    def foreground(self) -> bool:
        return user32.GetForegroundWindow() == self.hwnd

    def _on_current_desktop(self) -> bool:
        return bool(user32.IsWindowVisible(self.hwnd))

    def _focus_once(self) -> bool:
        if self.foreground():
            return True
        if user32.IsIconic(self.hwnd):
            user32.ShowWindow(self.hwnd, 9)  # SW_RESTORE
            time.sleep(0.5)
        if not self._on_current_desktop():
            user32.ShowWindow(self.hwnd, 5)  # SW_SHOW
            time.sleep(0.3)

        # Alt 点按可解除 Windows 的前台锁定。
        user32.keybd_event(0x12, 0, 0, 0)
        time.sleep(0.03)
        user32.keybd_event(0x12, 0, 2, 0)
        user32.SetForegroundWindow(self.hwnd)
        time.sleep(0.25)
        if self.foreground():
            return True

        # 某些情况下需要临时附加输入线程。
        cur_tid = int(kernel32.GetCurrentThreadId())
        fg = user32.GetForegroundWindow()
        fg_tid = 0
        if fg:
            fg_tid = int(user32.GetWindowThreadProcessId(fg, None))
        attached = False
        try:
            if fg_tid and fg_tid != cur_tid:
                attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
            user32.BringWindowToTop(self.hwnd)
            user32.SetForegroundWindow(self.hwnd)
            try:
                user32.SetFocus(self.hwnd)
            except Exception:
                pass
            time.sleep(0.25)
            return self.foreground()
        finally:
            if attached:
                user32.AttachThreadInput(cur_tid, fg_tid, False)

    def ensure_foreground(self) -> None:
        for _ in range(3):
            if self.foreground():
                return
            if self._focus_once():
                return
            time.sleep(0.15)
        raise RuntimeError(
            "无法将“少女前线”窗口切到前台。请勿让其他窗口遮挡/抢占焦点，然后重试。"
        )

    def _client(self) -> tuple[int, int, int, int]:
        x, y, w, h = client_rect(self.hwnd)
        if w < 320 or h < 180 or w <= 0 or h <= 0:
            raise RuntimeError(f"游戏客户区尺寸异常：{w}x{h}")
        if abs((w / h) - (REF_W / REF_H)) > 0.025:
            raise RuntimeError(
                f"游戏客户区不是 16:9：{w}x{h}。请使用 16:9 窗口（例如 1280x720/1920x1080）。"
            )
        return x, y, w, h

    def capture(self) -> np.ndarray:
        self.ensure_foreground()
        x, y, w, h = self._client()
        image = ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True).convert("RGB")
        if image.size != (REF_W, REF_H):
            image = image.resize((REF_W, REF_H), Image.Resampling.LANCZOS)
        return np.asarray(image, dtype=np.uint8)

    # ----- 坐标换算和输入 -----

    def click(self, x_ref: int, y_ref: int, settle: float = 0.08) -> None:
        self.ensure_foreground()
        x, y, w, h = self._client()
        sx = x + int(round(x_ref * w / REF_W))
        sy = y + int(round(y_ref * h / REF_H))
        user32.SetCursorPos(sx, sy)
        time.sleep(0.06)
        if not self.foreground():
            raise RuntimeError("准备点击时游戏窗口失去前台，已取消点击。")
        user32.mouse_event(0x0002, 0, 0, 0, 0)  # left down
        time.sleep(0.05)
        user32.mouse_event(0x0004, 0, 0, 0, 0)  # left up
        time.sleep(settle)

    def move_cursor(self, x_ref: int, y_ref: int) -> None:
        """只移动鼠标，不点击。"""
        self.ensure_foreground()
        x, y, w, h = self._client()
        sx = x + int(round(x_ref * w / REF_W))
        sy = y + int(round(y_ref * h / REF_H))
        user32.SetCursorPos(sx, sy)
        time.sleep(0.05)

    def press_esc(self) -> None:
        self.ensure_foreground()
        user32.keybd_event(0x1B, 0, 0, 0)
        time.sleep(0.05)
        user32.keybd_event(0x1B, 0, 2, 0)

    # ----- 画面识别 -----

    def score(self, img: np.ndarray, key: str) -> float:
        _filename, x, y, _threshold = TEMPLATES[key]
        return template_score(img, self._templates[key], x, y, search=2)

    def is_main(self, img: np.ndarray) -> bool:
        return self.score(img, "main") >= TEMPLATES["main"][3]

    def is_rd_page(self, img: np.ndarray) -> bool:
        return self.score(img, "rd_page") >= TEMPLATES["rd_page"][3]

    def is_enhancement(self, img: np.ndarray) -> bool:
        return self.score(img, "enhancement") >= TEMPLATES["enhancement"][3]

    def is_target_list(self, img: np.ndarray) -> bool:
        return self.score(img, "target_list") >= TEMPLATES["target_list"][3]

    def is_material_list(self, img: np.ndarray) -> bool:
        return self.score(img, "material_list") >= TEMPLATES["material_list"][3]

    def is_filter_modal(self, img: np.ndarray) -> bool:
        return self.score(img, "filter_modal") >= TEMPLATES["filter_modal"][3]

    def is_filter_panel(self, img: np.ndarray) -> bool:
        """筛选面板是否打开（用底部“确认”按钮判断，不受面板滚动位置影响）。"""
        return self.score(img, "filter_panel") >= TEMPLATES["filter_panel"][3]

    def is_overcap_warning(self, img: np.ndarray) -> bool:
        return (
            self.score(img, "overcap_warning")
            >= TEMPLATES["overcap_warning"][3]
        )

    def is_warning(self, img: np.ndarray) -> bool:
        return (
            self.score(img, "warning") >= TEMPLATES["warning"][3]
            or self.is_overcap_warning(img)
        )

    def warning_confirm_pos(self, img: np.ndarray) -> tuple[int, int]:
        if self.is_overcap_warning(img):
            return CLICK_OVERCAP_CONFIRM
        return CLICK_WARNING_CONFIRM

    def dismiss_warning_popups(
        self, img: np.ndarray, max_clicks: int = 4
    ) -> tuple[np.ndarray, int]:
        """连续关闭强化确认弹窗（例如“开发值超出上限”后紧接“高星级提示”）。"""
        clicks = 0
        while self.is_warning(img) and clicks < max_clicks:
            self.click(*self.warning_confirm_pos(img))
            clicks += 1
            time.sleep(0.55)
            img = self.capture()
        return img, clicks

    def is_max_level(self, img: np.ndarray) -> bool:
        return self.score(img, "max_level") >= TEMPLATES["max_level"][3]

    def wait_for(
        self,
        predicate: Callable[[np.ndarray], bool],
        timeout: float,
        description: str,
        interval: float = 0.3,
    ) -> np.ndarray:
        deadline = time.monotonic() + timeout
        last: Optional[np.ndarray] = None
        while True:
            last = self.capture()
            if predicate(last):
                return last
            if time.monotonic() >= deadline:
                score_info = ""
                if self.verbose:
                    score_info = f"（当前识别分数={{{', '.join(f'{k}:{self.score(last, k):.2f}' for k in TEMPLATES)}}}）"
                raise RuntimeError(f"等待画面超时：{description}{score_info}")
            time.sleep(interval)

    def wait_for_stable_cards(
        self,
        timeout: float,
        description: str,
        interval: float = 0.25,
        needed: int = 2,
        threshold: float = 0.8,
    ) -> np.ndarray:
        """等待 12 张卡片区域连续若干帧不再变化，避免在列表刷新/切换动画中选卡。

        round 2 中出现过“按旧画面匹配、点击时列表已换卡”的教训：只看到
        侧栏“智能选择”等标记就立即匹配卡片是不够的，必须确认卡片本身已稳定。
        """
        self.move_cursor(*NEUTRAL_CURSOR)
        time.sleep(0.15)
        prev = self.capture()
        stable = 0
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(interval)
            cur = self.capture()
            mads = card_mean_abs_diffs(prev, cur)
            if max(mads) < threshold:
                stable += 1
                if stable >= needed:
                    return cur
            else:
                stable = 0
            prev = cur
        raise RuntimeError(f"等待{description}稳定超时（卡片内容仍在变化）。")

    # ----- 页面导航 -----

    def go_home(self) -> np.ndarray:
        """连续按 ESC，直到看到主界面右侧黄底“战斗”按钮。"""
        # 某些界面需要多次 ESC，且漏按/焦点切换会多耗一两次；多给几次并
        # 在最后一次按键后仍检查一遍，避免“其实已经回到主界面却报失败”。
        max_presses = 12
        for i in range(max_presses + 1):
            img = self.capture()
            if self.is_main(img):
                return img
            if i >= max_presses:
                break
            # 装备强化等研发子页面里 ESC 有时不会触发返回；每 4 次 ESC
            # 或检测到仍在强化页时，改为点击左上角返回箭头退出当前页面。
            if i % 4 == 3 or self.is_enhancement(img):
                self.click(*CLICK_BACK)
                time.sleep(0.7)
                if self.verbose:
                    log(f"ESC 未离开页面，已点击左上返回箭头（ESC 已按 {i + 1} 次）")
                continue
            self.press_esc()
            time.sleep(0.55)
            if self.verbose:
                log(f"不在主界面，已按 ESC（第 {i + 1} 次）")
        raise RuntimeError("连续按 ESC 后仍未回到主界面。")

    def navigate_to_enhancement(self) -> None:
        self.go_home()
        self.click(*CLICK_RD)
        self.wait_for(self.is_rd_page, 5.0, "研发页面")
        self.click(*CLICK_ENHANCEMENT)
        self.wait_for(self.is_enhancement, 5.0, "装备强化主界面")
        log("已进入：研发 -> 装备强化")

    def _open_selection_with_retry(
        self, slot: tuple[int, int], is_page, desc: str, stable_desc: str
    ) -> np.ndarray:
        """点击选择槽进入目标/素材选择页；偶发点击被吞或还在转场时重试。"""
        for attempt in range(1, 6):
            img = self.capture()
            if not is_page(img):
                self.click(*slot)
                deadline = time.time() + 2.5
                while time.time() < deadline:
                    time.sleep(0.15)
                    img = self.capture()
                    if is_page(img):
                        break
            if is_page(img):
                if attempt > 1 and self.verbose:
                    log(f"第 {attempt} 次点击后成功进入{desc}")
                return self.wait_for_stable_cards(3.0, stable_desc)
            if self.verbose:
                log(f"点击选择槽后尚未进入{desc}，重试（{attempt}/5）")
            time.sleep(1.0)
        raise RuntimeError(f"多次点击后仍未能进入{desc}。")

    def open_target_selection(self) -> np.ndarray:
        return self._open_selection_with_retry(
            CLICK_TARGET_SLOT,
            self.is_target_list,
            "目标装备选择界面",
            "目标装备卡片列表",
        )

    def open_material_selection(self) -> np.ndarray:
        return self._open_selection_with_retry(
            CLICK_MATERIAL_SLOT,
            self.is_material_list,
            "强化素材选择界面",
            "强化素材卡片列表",
        )

    def leave_selection(self) -> np.ndarray:
        self.click(*CLICK_BACK)
        return self.wait_for(self.is_enhancement, 4.0, "返回装备强化主界面")

    # ----- 筛选框：星级（四星）+ 单个装备类型 -----

    def _wheel_filter_panel(self, up: bool, notches: int) -> None:
        """在筛选面板内滚动鼠标滚轮（面板可滚动，会保留上次的滚动位置）。"""
        self.ensure_foreground()
        self.move_cursor(*FILTER_WHEEL_POS)
        delta = 120 if up else -120
        for _ in range(max(0, int(notches))):
            user32.mouse_event(0x0800, 0, 0, ctypes.c_uint32(delta).value, 0)
            time.sleep(0.015)
        time.sleep(0.6)

    def _open_filter_panel(self, page: str, scroll_to_top: bool = True) -> np.ndarray:
        """打开 page 的“显示种类”筛选面板，并（可选）把面板滚回顶部。"""
        header = TARGET_FILTER_HEADER if page == "target" else MATERIAL_FILTER_HEADER
        img = self.capture()
        if not self.is_filter_panel(img):
            img = None
            for _ in range(3):
                self.click(*header)
                time.sleep(0.45)
                img = self.capture()
                if not self.is_filter_panel(img):
                    continue
                break
        if img is None or not self.is_filter_panel(img):
            raise RuntimeError(f"未能打开 {page} 页的“显示种类”筛选框。")
        if scroll_to_top:
            self._wheel_filter_panel(up=True, notches=FILTER_SCROLL_TO_TOP_NOTCHES)
            img = self.capture()
        if self.is_filter_panel(img):
            return img
        raise RuntimeError(f"未能打开 {page} 页的“显示种类”筛选框。")

    def _select_equip_type_cell(self, page: str, equip_type: str) -> None:
        """在当前打开的筛选面板里点击某个装备类型，并确认它变成橙色选中。

        游戏偶尔会吞掉筛选面板里的一次点击（日志中曾出现 798,395 点击后按钮仍为白色），
        因此未识别到橙色选中时等待片刻重试，最多 3 次；面板被关掉或三次都失败才报错。
        """
        center, need_bottom = EQUIP_TYPE_CELLS[equip_type]
        if need_bottom:
            self._wheel_filter_panel(up=False, notches=FILTER_SCROLL_TO_BOTTOM_NOTCHES)
        for attempt in range(1, 4):
            self.click(*center)
            time.sleep(0.55)
            img = self.capture()
            if not self.is_filter_panel(img):
                raise RuntimeError("点击装备类型后筛选框意外关闭。")
            if filter_cell_selected(img, center):
                if self.verbose:
                    extra = f"（第 {attempt} 次点击生效）" if attempt > 1 else ""
                    log(f"{page} 页：已选中装备类型“{equip_type}”{extra}")
                return
            if self.verbose:
                log(f"{page} 页：点击“{equip_type}”后未识别到选中状态，重试（{attempt}/3）")
            time.sleep(0.45)
        raise RuntimeError(f"点击装备类型“{equip_type}”后未能识别到选中状态。")

    def apply_type_filter(self, page: str, equip_type: Optional[str]) -> np.ndarray:
        """把 page 的“显示种类”设为“四星 +（可选）单个装备类型”，并等待列表稳定。

        每次先用“重置”清空既有条件（避免类型多选残留），再重新勾选“四星”
        和目标类型，最后点“确认”应用。
        """
        # 1) 打开面板并回到顶部，点“重置”清空所有条件（重置后面板会关闭）
        self._open_filter_panel(page, scroll_to_top=True)
        self.click(*FILTER_RESET_BTN)
        time.sleep(0.7)
        img = self.capture()
        if self.is_filter_panel(img):
            time.sleep(0.8)
            img = self.capture()
            if self.is_filter_panel(img):
                raise RuntimeError(f"{page} 页筛选重置后筛选框未关闭。")

        # 2) 重新打开面板（回到顶部）
        img = self._open_filter_panel(page, scroll_to_top=True)

        # 3) 勾选“四星”
        if not four_star_selected(img):
            self.click(*FOUR_STAR_CELL)
            time.sleep(0.5)
            img = self.capture()
            if not self.is_filter_panel(img):
                raise RuntimeError("点击“四星”后筛选框意外关闭。")
            self._wheel_filter_panel(up=True, notches=FILTER_SCROLL_TO_TOP_NOTCHES)
            img = self.capture()
            if not four_star_selected(img):
                raise RuntimeError("点击“四星”后未能识别到选中状态。")
            if self.verbose:
                log(f"{page} 页：已选中“四星”")
        else:
            if self.verbose:
                log(f"{page} 页：四星筛选已经处于选中状态")

        # 4) 单选装备类型（面板顶部是 配件 8 种，底部是 弹匣 6 种 + 人形 9 种）
        if equip_type is not None:
            self._select_equip_type_cell(page, equip_type)

        # 5) 点“确认”应用并等待面板关闭
        self.click(*FILTER_CONFIRM_BTN)
        closed = False
        for _ in range(12):
            time.sleep(0.25)
            img = self.capture()
            if not self.is_filter_panel(img):
                closed = True
                break
        if not closed:
            raise RuntimeError(f"{page} 页的筛选框未能关闭。")
        label = "四星" + (f"+{equip_type}" if equip_type else "")
        return self.wait_for_stable_cards(4.0, f"{page} {label}筛选后的卡片列表")

    # ----- 选择卡片：目标列表支持滚动，按名称跳过已耗尽候选 -----

    def _target_card_is_plus_ten(self, img: np.ndarray, card: TargetCardHit) -> bool:
        """滚动目标卡检测到的顶部可能有 1~2px 误差，±3px 容错判断 +10 角标。"""
        for dy in range(-3, 4):
            y = card.card_top + dy
            if y < 0 or y + CARD_H > img.shape[0]:
                continue
            if is_plus_ten_card(img[y : y + CARD_H, card.x : card.x + CARD_W]):
                return True
        return False

    def _wheel_target_list(self, up: bool, notches: int) -> None:
        """在目标列表区域内滚动鼠标滚轮（与素材列表使用同一列表可视区）。"""
        self.ensure_foreground()
        self.move_cursor(560, 300)
        delta = 120 if up else -120
        for _ in range(max(0, int(notches))):
            user32.mouse_event(0x0800, 0, 0, ctypes.c_uint32(delta).value, 0)
            time.sleep(0.015)

    def scroll_target_to_top(self) -> np.ndarray:
        """把目标列表滚回顶部并等待画面稳定（重新打开目标页本身也会重置到顶部）。"""
        img = self.wait_for_stable_cards(2.5, "目标列表")
        for _ in range(12):
            before = img
            self._wheel_target_list(up=True, notches=SCROLL_TOP_NOTCHES)
            img = self.wait_for_stable_cards(2.5, "目标列表")
            if self._list_region_diff(before, img) < 0.5:
                return img
        raise RuntimeError("未能把目标列表滚回顶部。")

    def find_usable_target(
        self,
        equip_type: str,
        filters: dict[str, Optional[str]],
        exhausted_refs: list[np.ndarray],
        on_name_exhausted: Optional[Callable[[str, np.ndarray], None]] = None,
        max_scrolls: int = MAX_TARGET_SCROLL_STEPS,
    ) -> TargetSearchResult:
        """在“四星 + equip_type”筛选后的目标页中滚动扫描全部卡片，找到第一个
        有同名非 +10 素材的目标。

        目标列表超过 12 张时会像素材列表一样纵向滚动；每步滚动 4 格（约 250px）
        小于卡片完整可见窗口（约 322px），因此任何卡片都会完整出现在某一步中。
        每次重新打开目标页会回到顶部，所以这里总是从顶部扫描，并用
        ``exhausted_refs``（该类型下已确认没有同名素材的装备名称灰度模板）跳过
        已耗尽名称的其他同名/重复卡片；+10 卡片如果仍在列表中也会跳过。

        对扫描到的候选名称：
          1. 选中卡片并保存名称模板为参照；
          2. 打开素材页，同步设置“四星 + equip_type”筛选；
          3. 从素材列表顶部滚动查找同名非 +10 素材；
          4. 找不到就把该名称模板交给 on_name_exhausted 持久化并继续重扫目标；
             找到则保持素材页打开，返回 PreparedTarget 给 merge_round。
        """
        attempted = False

        while True:
            target_list = self.open_target_selection()
            if filters.get("target_type") != equip_type:
                target_list = self.apply_type_filter("target", equip_type)
                filters["target_type"] = equip_type
                # 筛选刷新后保险起见再滚回顶部
                target_list = self.scroll_target_to_top()
            if not target_list_has_cards(target_list):
                if self.verbose:
                    log(f"类型“{equip_type}”筛选后的目标页没有卡片。")
                return TargetSearchResult(None, attempted, None)

            target: Optional[TargetInfo] = None
            img = target_list
            for step in range(max_scrolls + 1):
                cards = scan_target_cards(img)
                if self.verbose and (step == 0 or step % 10 == 0):
                    log(
                        f"目标页扫描（类型“{equip_type}”）：第 {step + 1} 屏，"
                        f"当前完整可见卡片 {len(cards)} 张"
                    )
                for card in cards:
                    if self._target_card_is_plus_ten(img, card):
                        if self.verbose:
                            log(
                                f"跳过目标页 +10 卡片：第{card.col + 1}列，"
                                f"顶部 y≈{card.card_top}"
                            )
                        continue
                    ref = target_card_name_gray(img, card)
                    if any(
                        name_ref_similarity(ref, old) >= NAME_MATCH_THRESHOLD
                        for old in exhausted_refs
                    ):
                        if self.verbose:
                            log(
                                f"跳过已确认无素材的同名目标：第{card.col + 1}列，"
                                f"顶部 y≈{card.card_top}"
                            )
                        continue

                    # 找到新的候选名称：点击该卡片进入强化界面
                    self.click(*card.center)
                    enh_img = self.wait_for(
                        self.is_enhancement, 5.0, "选择目标后的装备强化界面"
                    )
                    if self.is_max_level(enh_img):
                        raise RuntimeError(
                            "选中的目标已经是 +10。请确认目标列表的 +10 识别正确后再重试。"
                        )
                    attempted = True
                    target = TargetInfo(
                        ref, 0, card.col, 0, card_top=card.card_top
                    )
                    log(
                        f"检查强化目标（类型“{equip_type}”）："
                        f"目标页第 {card.col + 1} 列，卡片顶部 y≈{card.card_top}，"
                        "查找同名非 +10 素材…"
                    )
                    break
                if target is not None:
                    break

                if step >= max_scrolls:
                    break
                before = img
                self._wheel_target_list(up=False, notches=SCROLL_STEP_NOTCHES)
                img = self.wait_for_stable_cards(3.0, "目标装备卡片列表")
                if self._list_region_diff(before, img) < 0.5:
                    break

            if target is None:
                return TargetSearchResult(None, attempted, None)

            img = self.open_material_selection()
            if filters.get("material_type") != equip_type:
                img = self.apply_type_filter("material", equip_type)
                filters["material_type"] = equip_type

            hit, skipped, scroll_steps, reached_bottom, img = (
                self.find_material_scrolling(target, from_top=True)
            )
            if hit is None:
                self.leave_selection()
                scan_text = (
                    "已扫描到素材列表底部"
                    if reached_bottom
                    else f"扫描 {scroll_steps} 个滚动步到上限"
                )
                log(
                    f"类型“{equip_type}”目标（第 {target.col + 1} 列，"
                    f"顶部 y≈{target.card_top}）没有同名且非 +10 的素材"
                    f"（{scan_text}"
                    + (f"，跳过 +10 共 {skipped} 张" if skipped else "")
                    + "）；该名称已无可强化目标，继续检查同类型其他名称。"
                )
                if not any(
                    name_ref_similarity(target.name_ref, old) >= NAME_MATCH_THRESHOLD
                    for old in exhausted_refs
                ):
                    exhausted_refs.append(target.name_ref)
                if on_name_exhausted is not None:
                    on_name_exhausted(equip_type, target.name_ref)
                continue

            return TargetSearchResult(
                prepared=PreparedTarget(
                    target=target,
                    material_hit=hit,
                    material_img=img,
                    material_scroll_steps=scroll_steps,
                    material_skipped_plus10=skipped,
                ),
                attempted=True,
                last_target_index=None,
            )

    # ----- 素材页：可跨页滚动查找同名素材 -----

    def _wheel_material_list(self, up: bool, notches: int) -> None:
        """在素材列表区域内滚动鼠标滚轮，不点击任何卡片。"""
        self.ensure_foreground()
        self.move_cursor(560, 300)
        delta = 120 if up else -120
        for _ in range(max(0, int(notches))):
            user32.mouse_event(0x0800, 0, 0, ctypes.c_uint32(delta).value, 0)
            time.sleep(0.015)

    def _list_region_diff(self, a: np.ndarray, b: np.ndarray) -> float:
        x0, y0, x1, y1 = LIST_AREA
        aa = a[y0:y1, x0:x1].astype(np.float32)
        bb = b[y0:y1, x0:x1].astype(np.float32)
        return float(np.mean(np.abs(aa - bb)))

    def scroll_material_to_top(self) -> np.ndarray:
        """把素材列表滚回顶部并等画面稳定。

        返回的截图可作为本轮匹配的稳定起点；已到顶部时第一次比较就不会变化。
        """
        img = self.wait_for_stable_cards(2.5, "素材列表")
        # 素材列表最多约 300 个 4 星卡片行；120 格 x 12 次足够从任意位置
        # 回到顶部。正常刚打开列表时第一次来回就已无位移。
        for _ in range(12):
            before = img
            self._wheel_material_list(up=True, notches=SCROLL_TOP_NOTCHES)
            img = self.wait_for_stable_cards(2.5, "素材列表")
            if self._list_region_diff(before, img) < 0.5:
                return img
        raise RuntimeError("未能把素材列表滚回顶部。")

    def _is_plus_ten_hit(self, img: np.ndarray, hit: MaterialHit) -> bool:
        # 名称模板来自滚动目标页，峰值/卡片边界可能有 1~2px 误差；±3px 容错判断 +10 角标。
        for dy in range(-3, 4):
            y = hit.card_top + dy
            if y < 0 or y + CARD_H > img.shape[0]:
                continue
            if is_plus_ten_card(img[y : y + CARD_H, hit.x : hit.x + CARD_W]):
                return True
        return False

    def find_material_scrolling(
        self,
        target: TargetInfo,
        max_scrolls: int = MAX_MATERIAL_SCROLL_STEPS,
        from_top: bool = True,
    ) -> tuple[Optional[MaterialHit], int, int, bool, np.ndarray]:
        """向下滚动查找第一张同名、非 +10、完整可见的素材。

        from_top=True：先把素材列表滚回顶部再向下扫描。用于切换候选目标、
        新一轮第一次查找等需要完整扫描的场景（此时列表可能停在上一次扫到底的
        位置，或者处于未知位置）。

        from_top=False：直接沿用素材页当前滚动位置向下扫描。同一目标连续选
        素材时使用：上一次正确选中并确定后，该卡消失，同名的下一张只会出现在
        原位置或更后面；重新打开素材页时滚动位置也会保留，只有退回主界面才
        会重置。因此每次回顶是多余的，最多往下找一页即可。

        返回：(命中卡片或 None, 跳过的 +10 次数, 下滚步数, 是否到达底部, 当前截图)。
        每步滚轮 4 格（约 252px），小于“卡片完整可见窗口”约 322px，
        因此不会漏掉只在中途完整出现过的同名卡。
        """
        if from_top:
            img = self.scroll_material_to_top()
        else:
            img = self.wait_for_stable_cards(2.5, "素材列表")
        skipped = 0
        for step in range(max_scrolls + 1):
            hits = scan_name_hits(img, target.name_ref)
            for hit in hits:
                if self._is_plus_ten_hit(img, hit):
                    skipped += 1
                    if self.verbose:
                        log(
                            f"跳过同名 +10 素材（第{hit.col + 1}列，"
                            f"卡片顶部 y≈{hit.card_top}）"
                        )
                    continue
                return hit, skipped, step, False, img
            if step >= max_scrolls:
                break
            before = img
            self._wheel_material_list(up=False, notches=SCROLL_STEP_NOTCHES)
            img = self.wait_for_stable_cards(3.0, "素材列表")
            if self._list_region_diff(before, img) < 0.5:
                # 已经滚到素材列表底部；当前不动画面已在上面检查过。
                return None, skipped, step, True, img
            if self.verbose and (step + 1) % 20 == 0:
                log(f"素材列表扫描：已向下滚动 {step + 1} 步，暂未找到同名素材。")
        return None, skipped, max_scrolls, False, img

    def _abort_material_selection(self) -> None:
        """选中校验失败时只退出素材页，不点任何“确定”。"""
        try:
            self.click(*CLICK_BACK)
            self.wait_for(self.is_enhancement, 4.0, "返回装备强化主界面")
        except Exception:
            pass

    def click_material_and_verify(
        self,
        before: np.ndarray,
        hit: MaterialHit,
    ) -> np.ndarray:
        """点击滚动画面中的素材卡并校验被高亮的确实是这张卡。

        比较点击前后的素材卡片列表区域：选中卡变暗/出现白框，卡片内部差异应很大；
        被选中卡以外的列表区域必须保持不变。如果列表发生了滚动/换位，外侧区域
        会产生明显差异，因此该校验同样适用于翻页后的任意纵向位置。
        """
        x0, y0 = hit.x, hit.card_top
        self.click(*hit.center)
        self.move_cursor(*NEUTRAL_CURSOR)
        time.sleep(0.35)
        after = self.capture()
        inner_a = before[y0 + 4 : y0 + CARD_H - 4, x0 + 4 : x0 + CARD_W - 4].astype(
            np.float32
        )
        inner_b = after[y0 + 4 : y0 + CARD_H - 4, x0 + 4 : x0 + CARD_W - 4].astype(
            np.float32
        )
        inner_diff = float(np.mean(np.abs(inner_a - inner_b)))

        ax0, ay0, ax1, ay1 = LIST_AREA
        diff = np.mean(
            np.abs(
                before[ay0:ay1, ax0:ax1].astype(np.float32)
                - after[ay0:ay1, ax0:ax1].astype(np.float32)
            ),
            axis=2,
        )
        mask = np.ones(diff.shape, dtype=bool)
        px0 = max(0, x0 - 8 - ax0)
        px1 = min(ax1 - ax0, x0 + CARD_W + 8 - ax0)
        py0 = max(0, y0 - 8 - ay0)
        py1 = min(ay1 - ay0, y0 + CARD_H + 8 - ay0)
        mask[py0:py1, px0:px1] = False
        tx0, ty0, tx1, ty1 = TOAST_AVOID_ZONE
        mask[
            max(0, ty0 - ay0) : min(ay1 - ay0, ty1 - ay0),
            max(0, tx0 - ax0) : min(ax1 - ax0, tx1 - ax0),
        ] = False
        outer_diff = float(diff[mask].mean()) if mask.any() else 0.0

        if self.verbose:
            log(
                f"卡片选中校验：选中卡内部差异={inner_diff:.1f}，"
                f"其它列表区域差异={outer_diff:.2f}"
            )

        if inner_diff < 8.0 or outer_diff > 1.0:
            self._abort_material_selection()
            raise RuntimeError(
                "素材卡片选中校验失败：高亮变化与候选卡不一致或列表位置发生变化，"
                "已退出素材页且未点任何确定。请重新运行。"
            )
        return after

    # ----- 一轮合并 -----

    def merge_round(
        self,
        target: TargetInfo,
        equip_type: str,
        filters: dict[str, Optional[str]],
        max_materials: int,
        dry_run: bool,
        prefetched: Optional[PreparedTarget] = None,
    ) -> RoundOutcome:
        for used in range(1, max_materials + 1):
            if used == 1 and prefetched is not None:
                # 目标搜索阶段已选中目标并找到第一件同名素材，素材页当前保持打开。
                hit = prefetched.material_hit
                skipped = prefetched.material_skipped_plus10
                scroll_steps = prefetched.material_scroll_steps
                img = prefetched.material_img
            else:
                img = self.open_material_selection()
                # 素材筛选必须与当前目标类型一致：四星 + 同一装备类型
                if filters.get("material_type") != equip_type:
                    img = self.apply_type_filter("material", equip_type)
                    filters["material_type"] = equip_type

                # 同一目标的第 2 件及之后素材：素材页保留上次的滚动位置，
                # 消耗掉上一件后同名卡只会在原位置或更后面，直接从当前画面
                # 向下找，不再每次回顶。第 1 件（未预取时）从顶部做完整扫描。
                scan_from_top = used == 1
                hit, skipped, scroll_steps, reached_bottom, img = (
                    self.find_material_scrolling(target, from_top=scan_from_top)
                )
            if hit is None:
                self.leave_selection()
                if reached_bottom:
                    scan_start = (
                        "已从素材列表顶部扫描到底部"
                        if used == 1
                        else "已从当前位置向下扫描到底部"
                    )
                    log(
                        f"{scan_start}，没有同名且非 +10 的素材"
                        + (f"（沿路跳过 +10 共 {skipped} 张）" if skipped else "")
                        + "；按“不再有同名装备卡片”结束本轮。"
                    )
                else:
                    log(
                        f"已向下滚动 {scroll_steps} 步仍未找到同名且非 +10 的素材"
                        + (f"（沿路跳过 +10 共 {skipped} 张）" if skipped else "")
                        + "；为避免误选，结束本轮。"
                    )
                return RoundOutcome("no_material", used - 1)

            hit_text = (
                f"向下翻 {scroll_steps} 步后第 {hit.col + 1} 列"
                if scroll_steps
                else f"当前页第 {hit.col + 1} 列"
            )
            if dry_run:
                log(
                    f"[dry-run] 找到可用同名素材：{hit_text}，"
                    f"名称相似度={hit.similarity:.3f}，跳过+10={skipped}；未点击。"
                )
                self.leave_selection()
                return RoundOutcome("dry_run", 0)

            log(
                f"第 {used} 次素材：{hit_text}，同名度 {hit.similarity:.3f}"
                + (f"，沿路跳过 +10 共 {skipped} 张" if skipped else "")
            )
            before = self.capture()
            if self.is_warning(before) or self.is_filter_modal(before):
                raise RuntimeError("素材选择界面状态异常（出现弹窗），已停止。")
            # 点击前再用最新画面核对一次，防止列表在分析后、点击前又换卡。
            hit_crop = to_gray(
                before[hit.name_y : hit.name_y + NAME_H, hit.x + NAME_DX : hit.x + NAME_DX + NAME_W]
            )
            current_similarity = name_ref_similarity(target.name_ref, hit_crop, max_shift=0)
            current_is_plus10 = self._is_plus_ten_hit(before, hit)
            if current_similarity < NAME_MATCH_THRESHOLD or current_is_plus10:
                self._abort_material_selection()
                raise RuntimeError(
                    "素材列表在点击前发生变化（候选卡不再同名或变成 +10），"
                    "已退出素材页且未点确定。"
                )
            if self.verbose:
                log(f"点击前复核：同名度 {current_similarity:.3f}，非 +10")

            # 1) 点击素材卡片并确认高亮的确实是这张同名卡 -> 2) 素材选择界面的“确定”
            self.click_material_and_verify(before, hit)
            self.click(*CLICK_MATERIAL_CONFIRM)
            time.sleep(0.3)
            self.wait_for(self.is_enhancement, 5.0, "选择素材后返回强化界面")
            time.sleep(0.65)

            # 3) 强化界面的“确定”；四星素材通常会出现高星级提示，再点第三个“确定”。
            self.click(*CLICK_MAIN_CONFIRM)
            warning_shown = False
            warning_img: Optional[np.ndarray] = None
            # 提示框可能出现得稍慢；最多等 2 秒，避免事件慢时误判为没有提示。
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                time.sleep(0.25)
                img = self.capture()
                if self.is_warning(img):
                    warning_shown = True
                    warning_img = img
                    break
            if warning_shown:
                img, dismissed = self.dismiss_warning_popups(warning_img)
                if self.verbose and dismissed > 1:
                    log(f"连续关闭了 {dismissed} 个强化确认弹窗。")
                if self.is_warning(img):
                    raise RuntimeError("强化提示框未能关闭。")
            elif self.verbose:
                log("本次未出现强化提示框，直接等待强化完成。")

            # 等强化动画和结算完成。期间不要截到半途的 YES/NO 状态。
            time.sleep(4.0 if warning_shown else 3.0)
            img = self.capture()
            # 弹窗可能延迟出现（或前一个弹窗关闭后又弹出高星级提示）。
            if self.is_warning(img):
                img, dismissed = self.dismiss_warning_popups(img)
                if self.verbose:
                    log(f"延迟出现的强化确认弹窗已关闭（{dismissed} 个）。")
                if self.is_warning(img):
                    raise RuntimeError("强化完成后仍检测到强化提示框。")
                time.sleep(3.5)
                img = self.capture()
                if self.is_warning(img):
                    raise RuntimeError("强化完成后仍检测到强化提示框。")
            if self.is_max_level(img):
                log(f"第 {used} 次素材后，目标达到 +10（MAX）。本轮完成。")
                return RoundOutcome("max", used)

        raise RuntimeError(
            f"已使用 {max_materials} 次素材仍未达到 +10；为防止误操作已停止。"
        )


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def run(args: argparse.Namespace) -> int:
    hwnd, pid = resolve_window(args)
    ui = GameUI(hwnd, pid, verbose=args.verbose)
    if args.verbose:
        log(f"操作窗口：hwnd={hwnd} pid={pid}")

    types: list[str] = list(args.equip_types) if args.equip_types else list(EQUIP_TYPES)
    if args.verbose:
        log(f"装备类型顺序（{len(types)} 种）：" + " → ".join(types))

    if args.reset_target_progress:
        progress = TargetProgress.fresh()
        log("目标进度：已重置为 schema3 全类型滚动遍历进度（新 run_id，旧耗尽名称记录不再使用）。")
    else:
        progress = TargetProgress.load()
        if progress.migrated_from is not None:
            log(
                f"目标进度：检测到旧版 schema{progress.migrated_from} 进度，已升级为 "
                "schema3 全类型滚动遍历进度；旧游标不再使用，按所选类型顺序从头扫描"
                "（schema2 以前只记录过单个手工类型游标，不能据此跳过其他类型）。"
            )
        elif progress.finished_types:
            log(
                f"目标进度：已完成 {len(progress.finished_types)} 个类型，当前类型为"
                f"“{progress.equip_type or '无'}”。"
            )
    if args.start_target_index is not None:
        log(
            "提示：--start-target-index 是旧版“单页 12 张卡片游标”参数；目标列表改为"
            "全量滚动遍历后不再有固定页索引，本次忽略该参数。"
        )

    # 选择起始类型：优先继续上次保存的当前类型；否则选第一个未完成类型。
    type_pos = len(types)
    if progress.equip_type in types and progress.equip_type not in progress.finished_types:
        type_pos = types.index(progress.equip_type)
    else:
        for idx, t in enumerate(types):
            if t not in progress.finished_types:
                type_pos = idx
                break

    if type_pos >= len(types):
        if args.dry_run:
            log("dry-run：所选装备类型均已在进度中标记完成。")
        elif args.equip_types:
            log(
                "目标进度：所选装备类型均已标记完成；如需重新检查，使用 "
                "--reset-target-progress。"
            )
        else:
            log(
                "目标进度：全部装备类型均已标记完成；如需重新检查，使用 "
                "--reset-target-progress。"
            )
        return 0

    if progress.equip_type == types[type_pos]:
        log(
            f"目标进度：从类型“{types[type_pos]}”继续扫描（该类型已记录 "
            f"{len(progress.exhausted_refs(types[type_pos]))} 个无同名素材的名称模板）。"
        )
    else:
        log(f"目标进度：从类型“{types[type_pos]}”开始从头扫描。")

    ui.navigate_to_enhancement()
    filters: dict[str, Optional[str]] = {"target_type": None, "material_type": None}
    rounds_done = 0
    persist_progress = not args.dry_run

    while args.until_done or rounds_done < args.rounds:
        prepared: Optional[PreparedTarget] = None
        current_type: Optional[str] = None

        # 在当前类型内滚动遍历全部目标；没有可强化目标就切换下一个类型。
        while type_pos < len(types):
            equip_type = types[type_pos]
            if equip_type in progress.finished_types:
                type_pos += 1
                continue

            def _on_name_exhausted(t: str, ref: np.ndarray, _progress: TargetProgress = progress) -> None:
                if persist_progress:
                    _progress.mark_exhausted(t, ref)
                    _progress.equip_type = t
                    _progress.last_outcome = "no_material"
                    _progress.save()

            search = ui.find_usable_target(
                equip_type,
                filters,
                progress.exhausted_refs(equip_type),
                on_name_exhausted=_on_name_exhausted,
            )
            if search.prepared is not None:
                current_type = equip_type
                prepared = search.prepared
                break

            if search.attempted:
                log(
                    f"类型“{equip_type}”已滚动扫描完整个目标列表，没有剩余可强化目标；"
                    "标记该类型完成。"
                )
            else:
                log(f"类型“{equip_type}”没有可检查的可用目标卡片；标记该类型完成。")

            if persist_progress:
                progress.mark_type_finished(equip_type)
                next_pos = type_pos + 1
                while next_pos < len(types) and types[next_pos] in progress.finished_types:
                    next_pos += 1
                progress.equip_type = types[next_pos] if next_pos < len(types) else None
                progress.last_outcome = "type_exhausted"
                progress.save()
            type_pos += 1

        if prepared is None or current_type is None:
            if args.dry_run:
                log(
                    "dry-run：所选装备类型中都没有找到有同名素材的可用强化目标；"
                    "未消耗素材，目标进度未改变。"
                )
            else:
                progress.finished_all_types = all(
                    t in progress.finished_types for t in EQUIP_TYPES
                )
                progress.equip_type = None
                progress.last_outcome = "all_types_exhausted"
                progress.save()
                log("已遍历完所选装备类型，没有剩余可强化的同名装备目标。")
                log("目标进度已标记为所选类型遍历完毕；如需重新检查，使用 --reset-target-progress。")
            break

        target = prepared.target
        rnd = rounds_done + 1
        log(
            f"===== 第 {rnd} 轮开始（类型“{current_type}”，目标页第 "
            f"{target.col + 1} 列，卡片顶部 y≈{target.card_top}）====="
        )
        outcome = ui.merge_round(
            target,
            current_type,
            filters,
            max_materials=args.max_materials,
            dry_run=args.dry_run,
            prefetched=prepared,
        )
        rounds_done += 1

        if outcome.reason == "dry_run":
            log("dry-run 完成：未消耗任何素材（目标进度未改变）。")
            break
        if outcome.reason == "max":
            log(f"第 {rnd} 轮结果：目标 +10，使用 {outcome.used} 件同名素材。")
            if persist_progress:
                progress.equip_type = current_type
                progress.last_outcome = "max"
                progress.save()
        elif outcome.reason == "no_material":
            log(f"第 {rnd} 轮结果：没有可用同名素材，使用 {outcome.used} 件后结束。")
            if persist_progress:
                if progress.mark_exhausted(current_type, target.name_ref):
                    log(
                        f"已记录：类型“{current_type}”该装备名称已无可用同名素材；"
                        "后续扫描同类型时会跳过同名目标卡。"
                    )
                progress.equip_type = current_type
                progress.last_outcome = "no_material"
                progress.save()
        else:
            raise RuntimeError(f"未知的轮次结果：{outcome.reason}")

    if args.dry_run:
        log("脚本结束（dry-run，未执行强化）。")
    else:
        done_count = sum(1 for t in types if t in progress.finished_types)
        log(f"脚本结束：完成 {rounds_done} 轮；所选类型已完成 {done_count}/{len(types)} 个。")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="《少女前线》装备强化：合并同名装备（自动完成一轮或多轮）。",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--list-windows", action="store_true", help="列出所有“少女前线”窗口并退出")
    parser.add_argument(
        "--list-equip-types",
        action="store_true",
        help="按筛选面板中的顺序列出全部 23 种装备类型并退出",
    )
    parser.add_argument("--pid", type=int, help="指定游戏进程 PID（有多个游戏窗口时使用）")
    parser.add_argument("--hwnd", help="指定游戏窗口句柄，支持 0x 十六进制")
    parser.add_argument(
        "--equip-types",
        "--equip-type",
        dest="equip_types",
        help=(
            "本次要依次单选的装备类型，逗号/顿号分隔（例如 “消音器,穿甲弹”）；"
            "默认按面板顺序依次尝试全部 23 种。也可写 all/全部"
        ),
    )
    parser.add_argument(
        "--rounds",
        type=int,
        default=1,
        help="连续完成的轮数；每轮先在当前类型里滚动查找有同名素材的可用目标，完成后再继续",
    )
    parser.add_argument(
        "--until-done",
        "--all-types",
        dest="until_done",
        action="store_true",
        help="遍历并连续处理，直到所选装备类型全部检查完成（忽略 --rounds 轮数上限）",
    )
    parser.add_argument(
        "--max-materials",
        type=int,
        default=40,
        help="单轮最多使用的素材数量（安全上限）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="走完导航、筛选和滚动目标检查，报告第一个有同名素材的目标，不消耗素材",
    )
    parser.add_argument(
        "--start-target-index",
        type=int,
        help=(
            "旧版单页 12 张卡片游标（已由滚动全量遍历取代，仅为兼容旧命令保留；"
            "当前版本会忽略该参数）"
        ),
    )
    parser.add_argument(
        "--reset-target-progress",
        action="store_true",
        help="忽略目标进度与已记录的无素材名称，从第一个装备类型重新开始全量扫描",
    )
    parser.add_argument("--verbose", action="store_true", help="输出更多过程信息")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not IS_WINDOWS:
        print("此脚本只能在 Windows 桌面环境中运行。", file=sys.stderr)
        return 2
    if args.list_windows:
        list_windows()
        return 0
    if args.list_equip_types:
        for i, name in enumerate(EQUIP_TYPES, 1):
            print(f"{i:2d}. {name}")
        return 0
    if args.rounds < 1:
        parser.error("--rounds 必须 >= 1")
    if args.max_materials < 1:
        parser.error("--max-materials 必须 >= 1")
    if args.dry_run and args.rounds != 1:
        parser.error("--dry-run 只能与 --rounds 1 一起使用")
    if args.equip_types is not None:
        try:
            parsed = parse_equip_types_arg(args.equip_types)
        except ValueError as exc:
            parser.error(str(exc))
        if not parsed:
            parser.error("--equip-types 不能为空")
        args.equip_types = parsed
    if args.start_target_index is not None and args.verbose:
        print("提示：--start-target-index 已废弃并被忽略。", file=sys.stderr)

    try:
        return run(args)
    except KeyboardInterrupt:
        print("\n已取消。", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"\n[错误] {exc}", file=sys.stderr)
        if args.verbose:
            import traceback

            traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
