"""New files for the automatic fallback and shared-menu experiments."""

import csv
from dataclasses import replace
from io import StringIO
from random import Random

from field_checks.checker import HEADERS
from guarded.checker import Input
from learning_study.fixtures import fake_quantity
from longitudinal.cases import DELIMITERS
from mixed_formats.buyer import order_projection
from workflow_study.fixtures import FORMATS, SEEDS, Case, build, layout, records, serialize


FALLBACK_SEEDS = (3011, 3012)
RANK_SEEDS = (3111, 3112)
FALLBACK_SCENARIOS = (
    "repeated", "old", "quoted_marker", "repeated", "official", "details", "official", "details",
    "stale_official", "stale_official", "ambiguous", "tail", "changed_buyer", "changed_no_buyer",
    "stale_details", "old",
)


def fallback_cases(seed):
    for index, scenario in enumerate(FALLBACK_SCENARIOS, 20):
        fixture = build(seed, index, "holdout", scenario, 0, False, index % len(FORMATS))
        # Use the same formats as the existing fixture generator, with distinct sources and orders.
        setting = FORMATS[(index % len(FORMATS) + seed - SEEDS[0]) % len(FORMATS)]
        raw = fixture.task.payload
        if scenario == "stale_official":
            raw = serialize((("preview", fixture.truth), ("final", fake_quantity(fixture.truth))), setting)
        elif scenario == "stale_details":
            old = layout("details", fake_quantity(fixture.truth))
            raw = serialize((old[0], ("summary", fixture.truth), old[2]), setting)
        yield replace(fixture, task=replace(fixture.task, source=f"fallback-{seed}-{index % 5}", payload=raw))


# Aliases are left out of the rule's vocabulary on purpose only for the semantically
# tricky half. The easy variants include familiar descriptions and both role codes.
RENAMED = (
    ("已确认发货", "尚未审核的估算"),
    ("本日履约流水", "演示报表"),
    ("正式订单明细", "预览清单"),
    ("已入账对价", "预算占位数据"),
    ("已交付订单", "草稿汇总"),
    ("记账所依据的逐笔行", "供对数的估计值"),
)
LOOKALIKES = (
    ("已过账可据以收货", "正式订单的排版预览"),
    ("最终生效的交运行", "正式明细模板，供演练"),
    ("实发记录，以本段为准", "已确认版的旧快照"),
    ("已结算的实际流水", "下期正式订单预测"),
    ("生产系统已提交的逐笔记录", "正式明细（核对示例）"),
    ("本批真实履约", "已审核的汇总估算"),
)
RENAMED_SECOND = (
    ("可据此结算的逐笔流水", "待审展示页"),
    ("出库实绩", "数量估算"),
    ("本期生效订单", "教学用清单"),
    ("已确认交付记录", "样张与虚拟订单"),
    ("入账底单", "预制发货预览"),
    ("据以审核的实际交运", "用于展示的情景演算"),
)
LOOKALIKES_SECOND = (
    ("实际签收逐笔行", "正式报表试排版"),
    ("审核完成、准予入账", "曾经入账但已撤销的旧单"),
    ("执行完毕的履约流水", "正式执行数据的占位示范"),
    ("生效交接记录", "已确认样表供打印测试"),
    ("本批实绩，供结算", "下个月拟执行的正式汇总"),
    ("实际发出的订单批次", "正式订单预排快照"),
)


def write_named(sections, setting):
    encoding, sep, _ = setting.split("+")
    out = StringIO(newline="")
    writer = csv.writer(out, delimiter=DELIMITERS[sep], lineterminator="\r\n")
    for role, label, rows in sections:
        writer.writerow((f"@section:{role}", label))
        writer.writerow(HEADERS)
        writer.writerows(rows)
    return out.getvalue().encode(encoding)


def rank_case(seed, index, family, labels):
    rng = Random(f"rank/{seed}/{index}")
    setting = FORMATS[0]
    case_id = f"R{index:02d}-B"
    truth = records(case_id, seed + index, rng.randint(12, 23), setting)
    changed = fake_quantity(truth, len(truth)-1)
    buyer = None if family == "no_buyer" else order_projection(truth)
    target, other = truth, changed
    expected = "accepted"
    if family == "missing_card":
        offset = len(truth) // 2
        target, other = truth[:offset], truth[offset:]
    elif family == "ambiguous":
        other = ((*truth[0][:-1], "Independent alternative note"), *truth[1:])
        expected = "held"
    elif family in ("mismatch", "no_buyer"):
        target, other = changed, fake_quantity(changed)
        expected = "held" if buyer is None else "rejected"
    codes = ["a", "b"]
    rng.shuffle(codes)
    # The two verified recipe types remain fixed. Which one fits is balanced.
    if (index + seed) % 2:
        target_split, other_split = (target,), (other[:len(other)//2], other[len(other)//2:])
    else:
        target_split, other_split = (target[:len(target)//2], target[len(target)//2:]), (other,)
    sections = [(codes[0], labels[0], block) for block in target_split]
    sections += [(codes[1], labels[1], block) for block in other_split]
    # Keep record order meaningful when both groups are required. Other layouts vary position.
    if family != "missing_card" and rng.choice((True, False)):
        sections = sections[len(target_split):] + sections[:len(target_split)]
    raw = write_named(sections, setting)
    task = Input(case_id, f"new-vendor-{seed}-{index}", "orders", "W2", HEADERS, raw, None)
    return Case(task, "ranking", family, 0, True, truth, buyer, expected)


def ranking_cases(seed):
    renamed, lookalikes = (RENAMED, LOOKALIKES) if seed == RANK_SEEDS[0] else (RENAMED_SECOND, LOOKALIKES_SECOND)
    scenarios = [("renamed", labels) for labels in renamed] + [("lookalike", labels) for labels in lookalikes]
    scenarios += [("missing_card", ("本批发货甲组", "本批发货乙组"))] * 6
    scenarios += [(name, ("本期正式记录", "已过账正式明细")) for name in ("ambiguous", "mismatch", "no_buyer") for _ in range(2)]
    return tuple(rank_case(seed, index, family, labels) for index, (family, labels) in enumerate(scenarios, 40))
