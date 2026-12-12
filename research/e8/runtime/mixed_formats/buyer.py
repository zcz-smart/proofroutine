from field_checks.checker import Check, DIRECTORY, ID, check_fields
SITE_DIRECTORY = {**DIRECTORY, 'A51': ('PL', DIRECTORY['A51'][1] | {'Lodz Cœur'}), 'L72': ('FR', DIRECTORY['L72'][1] | {'Lyon Cœur'})}

def order_projection(rows):
    return tuple(sorted(((row[0], row[1], row[4], row[5], row[6], row[7], row[8]) for row in rows)))

def inspect_rows(parsed, orders, *, order_id_pattern=ID):
    base = check_fields(parsed, SITE_DIRECTORY, order_id_pattern=order_id_pattern)
    if not base.ok or orders is None:
        return base
    observed = order_projection(parsed.rows)
    if tuple((row[0] for row in observed)) != tuple((row[0] for row in orders)):
        return Check(('buyer_order_set_mismatch',), base.registered)
    if observed != orders:
        return Check(('buyer_order_fields_mismatch',), base.registered)
    return base
