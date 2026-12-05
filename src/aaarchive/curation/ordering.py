"""Stable SQL order shared by episode and full-item projections."""

CURATION_EPISODE_ORDER_BY = (
    "CASE WHEN e.episode_order IS NULL OR e.order_state='unknown' THEN 1 ELSE 0 END, "
    "e.episode_order, e.id"
)

CURATION_ITEM_ORDER_BY = (
    "CASE WHEN i.episode_id IS NULL THEN 2 "
    "WHEN e.episode_order IS NULL OR e.order_state='unknown' THEN 1 ELSE 0 END, "
    "CASE WHEN i.episode_id IS NULL OR e.episode_order IS NULL "
    "OR e.order_state='unknown' THEN 9223372036854775807 ELSE e.episode_order END, "
    "COALESCE(e.id, i.episode_id, 9223372036854775807), "
    "CASE i.section WHEN 'main' THEN 0 WHEN 'supplement' THEN 1 ELSE 2 END, "
    "i.item_order, i.id"
)
