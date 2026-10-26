from brain.classification import resolve_level

RULES = {"hr": "confidential", "payroll": "restricted"}
TREE = {"payroll": ["hr"], "hr": ["root"], "eng": ["root"], "root": []}


def test_direct() -> None:
    assert resolve_level(["hr"], TREE, RULES, "internal") == "confidential"


def test_nested_override() -> None:
    assert resolve_level(["payroll"], TREE, RULES, "internal") == "restricted"


def test_inherited_from_grandparent() -> None:
    tree = {"sub": ["payroll"], **TREE}
    assert resolve_level(["sub"], tree, {"hr": "confidential"}, "internal") == "confidential"


def test_multiple_parents_nearest_then_lexicographic() -> None:
    tree = {"a": ["hr"], "b": []}
    # b is a direct parent with a rule: nearest beats a's grandparent rule.
    assert resolve_level(["a", "b"], tree, {"hr": "x", "b": "y"}, "d") == "y"
    # Same depth: lexicographically-first folder id wins.
    assert resolve_level(["b", "a"], {}, {"a": "A", "b": "B"}, "d") == "A"


def test_cycle() -> None:
    tree = {"a": ["b"], "b": ["a"]}
    assert resolve_level(["a"], tree, {}, "internal") == "internal"
    assert resolve_level(["a"], tree, {"b": "secret"}, "internal") == "secret"


def test_depth_cap() -> None:
    chain = {f"f{i}": [f"f{i + 1}"] for i in range(10)}
    rules = {"f5": "restricted"}
    assert resolve_level(["f0"], chain, rules, "d") == "restricted"
    assert resolve_level(["f0"], chain, rules, "d", max_depth=3) == "d"


def test_default() -> None:
    assert resolve_level([], TREE, RULES, "internal") == "internal"
    assert resolve_level(["eng"], TREE, RULES, "internal") == "internal"
    assert resolve_level(["unknown"], TREE, RULES, "internal") == "internal"
