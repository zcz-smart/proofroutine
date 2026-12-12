"""The dual directional totals for GPX elevation pairs."""

from decimal import Decimal


def elevation_totals(pairs):
    gain = loss = Decimal(0)
    for left, right in pairs:
        change = right - left
        if change > 0:
            gain += change
        elif change < 0:
            loss -= change
    return {"gain_m": format(gain, ".3f"), "loss_m": format(loss, ".3f")}
