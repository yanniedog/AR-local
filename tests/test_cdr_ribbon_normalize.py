

def test_lvr_bounds_parse_constraints_signalled_only_by_name():
    from cdr_ribbon_normalize import extract_product_lvr_constraints, parse_lvr_bounds_from_constraints

    product = {"constraints": [{"constraintType": "MAX_LIMIT", "name": "Maximum LVR", "additionalValue": "0.8"}]}
    kept = extract_product_lvr_constraints(product)
    assert len(kept) == 1
    assert parse_lvr_bounds_from_constraints(kept) == (None, 0.8)


def test_lvr_bound_direction_uses_the_name_when_the_type_is_generic():
    from cdr_ribbon_normalize import parse_lvr_bounds_from_constraints

    assert parse_lvr_bounds_from_constraints([{"constraintType": "OTHER", "name": "Minimum LVR", "additionalValue": "0.6"}]) == (0.6, None)
